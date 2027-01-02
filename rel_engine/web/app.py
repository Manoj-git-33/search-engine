"""FastAPI web server for REL Group - Global Intelligence."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel

load_dotenv()

from rel_engine.auth import can_review_findings, can_run_research, can_view_sensitive
from rel_engine.buyers import score_and_classify_buyers
from rel_engine.electromind_bridge import run_electromind_analysis
from rel_engine.ingest import ingest_file
from rel_engine.market_analysis import analyze_part_market
from rel_engine.collectors.firecrawl import FirecrawlClient
from rel_engine.collectors.searxng import SearXNGClient
from rel_engine.models import PartInput, UserRole, utc_now_iso
from rel_engine.reports import compute_market_view, export_excel, export_pdf
from rel_engine.research import get_provider
from rel_engine.storage import DEFAULT_DB_PATH, Storage, is_result_fresh
from rel_engine.verifier import build_part_result, verify_claims

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = Path(__file__).resolve().parent / "static"
REPORTS_DIR = PROJECT_ROOT / "reports"
DB_PATH = Path(os.getenv("REL_DB_PATH", str(PROJECT_ROOT / DEFAULT_DB_PATH)))

SECRET_KEY = os.getenv("REL_WEB_SECRET") or secrets.token_hex(32)
SESSION_COOKIE = "rel_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12 hours
serializer = URLSafeTimedSerializer(SECRET_KEY, salt="rel-intel-session")

storage = Storage(DB_PATH)
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
LOGIN_ATTEMPTS: dict[str, list[float]] = {}
LOGIN_LOCK = threading.Lock()

app = FastAPI(
    title="REL Group – Global Intelligence",
    description="Web portal for automated part research, supplier comparison, buyer intelligence, and source-backed verification.",
    version="1.0.0",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------


class LoginPayload(BaseModel):
    username: str
    password: str


class LookupPayload(BaseModel):
    part_number: str
    description: str = ""
    countries: list[str] = []
    provider: str = "demo"
    refresh: bool = False


class ReviewPayload(BaseModel):
    approve: bool


def _user_info(username: str, role: UserRole) -> dict[str, Any]:
    return {
        "username": username,
        "role": role.value,
        "permissions": {
            "can_view_sensitive": can_view_sensitive(role),
            "can_run_research": can_run_research(role),
            "can_review_findings": can_review_findings(role),
        },
    }


def get_current_user(request: Request) -> tuple[str, UserRole]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        data = serializer.loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    username = str(data.get("username", ""))
    role = storage.get_user_role(username)
    if role is None:
        raise HTTPException(status_code=401, detail="Account no longer exists")
    return username, role


def _list_runs(limit: int = 10) -> list[dict[str, Any]]:
    with storage._connect() as conn:  # noqa: SLF001
        rows = conn.execute(
            """
            SELECT run_id, source_file, created_by, countries, provider,
                   total_rows, valid_count, issues_json, created_at
            FROM runs
            ORDER BY run_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            issues = json.loads(r["issues_json"])
        except (TypeError, json.JSONDecodeError):
            issues = []
        out.append(
            {
                "run_id": r["run_id"],
                "source_file": r["source_file"],
                "created_by": r["created_by"],
                "countries": [c for c in (r["countries"] or "").split(",") if c],
                "provider": r["provider"],
                "total_rows": r["total_rows"],
                "valid_count": r["valid_count"],
                "issues_count": len(issues),
                "issues": issues,
                "created_at": r["created_at"],
            }
        )
    return out


def _serialize_part_summary(result) -> dict[str, Any]:
    buyer_counts = {"Confirmed": 0, "Probable": 0, "Potential": 0}
    for b in result.buyers:
        buyer_counts[b.buyer_type.value] = buyer_counts.get(b.buyer_type.value, 0) + 1
    countries = sorted(
        {
            *(s.country for s in result.suppliers if s.country and s.country != "Not found"),
            *(b.country for b in result.buyers if b.country and b.country != "Not found"),
        }
    )
    return {
        "part_number": result.part_number,
        "original_description": result.original_description,
        "status": result.status,
        "product_name": result.details.product_name,
        "part_type": result.details.part_type,
        "in_production": result.details.in_production,
        "manufacturer": result.manufacturer.name,
        "manufacturer_country": result.manufacturer.country,
        "suppliers_count": len(result.suppliers),
        "buyers_count": len(result.buyers),
        "buyer_counts": buyer_counts,
        "alternatives_count": len(result.alternatives),
        "conflicts_count": len(result.conflicts),
        "rejected_count": len(result.rejected_claims),
        "findings_count": len(result.findings),
        "countries": countries,
        "updated_at": result.updated_at,
    }


def _parse_countries(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [c.strip().upper() for c in raw if c.strip() and c.strip().upper() != "ALL"]
    return [c.strip().upper() for c in raw.split(",") if c.strip() and c.strip().upper() != "ALL"]


def _research_single(part: PartInput, country_list: list[str], provider_name: str, refresh: bool):
    cached = None if refresh else storage.get_part_result(part.part_number)
    if cached is not None and is_result_fresh(cached, max_age_days=7):
        has_data = (
            cached.details.product_name != "Not found"
            or cached.manufacturer.name != "Not found"
            or bool(cached.suppliers)
        )
        is_demo_cached = any("example.com" in (u or "") for u in cached.details.source_urls) or (
            cached.status == "demo"
        )
        desc_matches = (cached.original_description or "").strip().lower() == (part.description or "").strip().lower()
        # M2: Never serve demo results for a live run, and require matching description
        if provider_name == "live" and is_demo_cached:
            cached = None
        elif (has_data or provider_name == "demo") and desc_matches:
            return cached, True
    res_provider = get_provider(provider_name)
    if hasattr(res_provider, "brand_domains"):
        res_provider.brand_domains = storage.list_brand_domains()
    raw_claims, pages = res_provider.research_part(part, country_list)
    verified, rejected, conflicts = verify_claims(
        part.part_number, part.description, raw_claims, pages
    )
    part_res = build_part_result(part.part_number, part.description, verified, rejected, conflicts)
    part_res.buyers = score_and_classify_buyers(verified, part_res.machines, country_list)
    part_res.dynamic_product = getattr(res_provider, "_last_dynamic_product", None)
    for b_name, b_dom in (getattr(res_provider, "_learned_brand_domains", None) or {}).items():
        storage.save_brand_domain(b_name, b_dom)
    storage.save_part_result(part_res)
    return part_res, False


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/login")
def login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    username = payload.username.strip()
    rl_key = f"{client_ip}:{username.lower()}"
    now = time.time()
    with LOGIN_LOCK:
        recent = [t for t in LOGIN_ATTEMPTS.get(rl_key, []) if now - t < 60.0]
        if len(recent) >= 5:
            raise HTTPException(status_code=429, detail="Too many login attempts. Try again in 60 seconds.")
        LOGIN_ATTEMPTS[rl_key] = recent
    role = storage.authenticate(username, payload.password)
    if role is None:
        with LOGIN_LOCK:
            LOGIN_ATTEMPTS.setdefault(rl_key, []).append(now)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.pop(rl_key, None)
    token = serializer.dumps({"username": username})
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
    )
    storage.log_action(username, "web_login", "session", f"role={role.value}")
    return _user_info(username, role)


@app.post("/api/logout")
def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(SESSION_COOKIE)
    return {"status": "signed_out"}


@app.get("/api/providers/health")
def providers_health() -> dict[str, Any]:
    """Live health checks for search and scraping providers (no secrets exposed)."""
    searx = SearXNGClient(timeout=2.5, max_retries=1).health_check(timeout=2.5)
    firecrawl = FirecrawlClient(timeout=2.5, max_retries=1).health_check(timeout=2.5)
    return {
        "checked_at": utc_now_iso(),
        "providers": {
            "searxng": searx,
            "firecrawl": firecrawl,
            "serper_fallback": {"configured": bool(os.getenv("SERPER_API_KEY", "").strip())},
            "gemini": {"configured": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip())},
            "httpx_beautifulsoup_fallback": {"healthy": True},
        },
    }


@app.get("/api/me")
def me(user: tuple[str, UserRole] = Depends(get_current_user)) -> dict[str, Any]:
    username, role = user
    return {
        **_user_info(username, role),
        "serper_configured": bool(os.getenv("SERPER_API_KEY")),
    }


@app.get("/api/dashboard")
def get_dashboard(
    q: Optional[str] = None,
    country: Optional[str] = None,
    buyer_type: Optional[str] = None,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    all_results = storage.list_part_results()

    # Global KPIs across all saved research
    kpis = {
        "parts_researched": len(all_results),
        "in_progress": sum(1 for r in all_results if r.status == "in_progress"),
        "suppliers_found": sum(len(r.suppliers) for r in all_results),
        "possible_buyers": sum(len(r.buyers) for r in all_results),
        "confirmed_buyers": sum(
            1 for r in all_results for b in r.buyers if b.buyer_type.value == "Confirmed"
        ),
        "conflicts": sum(len(r.conflicts) for r in all_results),
        "rejected_claims": sum(len(r.rejected_claims) for r in all_results),
    }

    # Filtered list
    filtered = all_results
    if q:
        ql = q.strip().lower()
        filtered = [
            r
            for r in filtered
            if ql in r.part_number.lower()
            or ql in r.original_description.lower()
            or ql in r.details.product_name.lower()
            or ql in r.manufacturer.name.lower()
            or any(ql in s.supplier_name.lower() for s in r.suppliers)
            or any(ql in b.company_name.lower() for b in r.buyers)
        ]
    if country and country.upper() != "ALL":
        cl = country.strip().lower()
        filtered = [
            r
            for r in filtered
            if any(s.country.lower() == cl for s in r.suppliers)
            or any(b.country.lower() == cl for b in r.buyers)
        ]
    if buyer_type and buyer_type.upper() != "ALL":
        bt = buyer_type.strip().lower()
        filtered = [
            r
            for r in filtered
            if any(b.buyer_type.value.lower() == bt for b in r.buyers)
        ]

    # Flattened buyers directory for Buyers Intelligence view
    buyers_dir: list[dict[str, Any]] = []
    for r in filtered:
        for b in r.buyers:
            if country and country.upper() != "ALL" and b.country.lower() != country.lower():
                continue
            if buyer_type and buyer_type.upper() != "ALL" and b.buyer_type.value.lower() != buyer_type.lower():
                continue
            if q:
                ql = q.strip().lower()
                if (
                    ql not in b.company_name.lower()
                    and ql not in r.part_number.lower()
                    and ql not in r.details.product_name.lower()
                ):
                    continue
            buyers_dir.append(
                {
                    "part_number": r.part_number,
                    "product_name": r.details.product_name,
                    **b.model_dump(),
                }
            )
    buyers_dir.sort(key=lambda item: (-item["score"], item["company_name"]))

    # Available countries for filter dropdown
    available_countries = sorted(
        {
            *(
                s.country.upper()
                for r in all_results
                for s in r.suppliers
                if s.country and s.country != "Not found"
            ),
            *(
                b.country.upper()
                for r in all_results
                for b in r.buyers
                if b.country and b.country != "Not found"
            ),
        }
    )

    return {
        "kpis": kpis,
        "market_view": compute_market_view(all_results),
        "available_countries": available_countries,
        "parts": [_serialize_part_summary(r) for r in filtered],
        "buyers": buyers_dir,
        "recent_runs": _list_runs(limit=8),
        "serper_configured": bool(os.getenv("SERPER_API_KEY")),
    }


@app.get("/api/parts/{part_number}")
def get_part_detail(
    part_number: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    _, role = user
    result = storage.get_part_result(part_number)
    if not result:
        raise HTTPException(status_code=404, detail=f"Part '{part_number}' not found.")
    show_sensitive = can_view_sensitive(role)
    sensitive = storage.get_sensitive(result.part_number) if show_sensitive else None
    em_analysis = run_electromind_analysis(result, sensitive=sensitive, show_sensitive=show_sensitive)
    return {
        "part": result.model_dump(),
        "show_sensitive": show_sensitive,
        "sensitive": sensitive.model_dump() if sensitive else None,
        "electromind": em_analysis.model_dump(),
    }


@app.post("/api/upload")
async def upload_and_run(
    file: UploadFile = File(...),
    countries: str = Form("US,UK,DE,IN"),
    provider: str = Form("demo"),
    refresh: bool = Form(False),
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    username, role = user
    if not can_run_research(role):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role.value}' is read-only and cannot run research.",
        )

    raw_filename = file.filename or "upload.xlsx"
    filename = Path(raw_filename.replace("\\", "/")).name or "upload.xlsx"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".xlsx", ".csv"}:
        raise HTTPException(
            status_code=400,
            detail="Only Excel (.xlsx) and CSV (.csv) files are supported.",
        )

    provider_clean = provider.strip().lower()
    if provider_clean not in {"demo", "live"}:
        raise HTTPException(status_code=400, detail="Provider must be 'demo' or 'live'.")

    # S1: Never trust client-supplied path; write to a random safe filename
    tmp_dir = Path(tempfile.mkdtemp(prefix="rel_upload_"))
    tmp_path = tmp_dir / f"{uuid.uuid4().hex}{suffix}"
    try:
        with tmp_path.open("wb") as fh:
            shutil.copyfileobj(file.file, fh)

        try:
            ingest = ingest_file(tmp_path)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read file: {exc}") from exc

        country_list = _parse_countries(countries)
        run_id = storage.record_run(ingest, username, country_list, provider_clean)
        for part in ingest.valid_parts:
            storage.merge_sensitive(part.part_number, part.sensitive)

        job_id = uuid.uuid4().hex[:12]
        total_parts = len(ingest.valid_parts)
        with JOBS_LOCK:
            JOBS[job_id] = {
                "job_id": job_id,
                "run_id": run_id,
                "status": "running" if total_parts else "completed",
                "source_file": filename,
                "provider": provider_clean,
                "countries": country_list,
                "total_rows": ingest.total_rows,
                "valid_count": total_parts,
                "completed_count": 0,
                "cached_count": 0,
                "current_part": ingest.valid_parts[0].part_number if total_parts else "",
                "started_at": time.time(),
                "eta_seconds": None,
                "issues": [i.model_dump() for i in ingest.issues],
                "sensitive_columns_detected": ingest.sensitive_columns_detected,
                "errors": [],
                "part_numbers": [p.part_number for p in ingest.valid_parts],
                "parts": [],
                "report_filename": None,
                "pdf_filename": None,
            }

        def _run_job() -> None:
            results = []
            cached_count = 0
            errors: list[dict[str, str]] = []
            t_start = time.time()

            def _process_part(p: PartInput):
                return p.part_number, _research_single(p, country_list, provider_clean, refresh=refresh)

            if ingest.valid_parts:
                workers = min(12, len(ingest.valid_parts))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = {pool.submit(_process_part, p): p.part_number for p in ingest.valid_parts}
                    done_n = 0
                    for fut in as_completed(futures):
                        pn = futures[fut]
                        done_n += 1
                        try:
                            _, (part_res, was_cached) = fut.result()
                            if was_cached:
                                cached_count += 1
                            results.append(part_res)
                        except Exception as exc:
                            errors.append({"part_number": pn, "error": str(exc)})
                        elapsed = time.time() - t_start
                        rate = done_n / max(elapsed, 0.1)
                        eta = int((total_parts - done_n) / rate) if rate > 0 else None
                        with JOBS_LOCK:
                            JOBS[job_id]["completed_count"] = done_n
                            JOBS[job_id]["cached_count"] = cached_count
                            JOBS[job_id]["current_part"] = pn
                            JOBS[job_id]["eta_seconds"] = eta

            REPORTS_DIR.mkdir(parents=True, exist_ok=True)
            report_file = REPORTS_DIR / f"{Path(filename).stem}_report.xlsx"
            pdf_file = REPORTS_DIR / f"{Path(filename).stem}_report.pdf"
            if results:
                export_excel(
                    results,
                    report_file,
                    storage=storage,
                    show_sensitive=can_view_sensitive(role),
                )
                export_pdf(
                    results,
                    pdf_file,
                    storage=storage,
                    show_sensitive=can_view_sensitive(role),
                )

            with JOBS_LOCK:
                JOBS[job_id].update(
                    {
                        "status": "completed",
                        "completed_count": total_parts,
                        "cached_count": cached_count,
                        "eta_seconds": 0,
                        "errors": errors,
                        "parts": [_serialize_part_summary(r) for r in results],
                        "report_filename": report_file.name if results else None,
                        "pdf_filename": pdf_file.name if results else None,
                    }
                )

        if total_parts:
            threading.Thread(target=_run_job, daemon=True).start()

        with JOBS_LOCK:
            return dict(JOBS[job_id])
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.get("/api/jobs/{job_id}")
def get_job_status(
    job_id: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    _ = user
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        return dict(job)


@app.post("/api/lookup")
def single_lookup(
    payload: LookupPayload,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    username, role = user
    if not can_run_research(role):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role.value}' is read-only and cannot run research.",
        )
    part_no = payload.part_number.strip()
    if not part_no:
        raise HTTPException(status_code=400, detail="Part number is required.")
    provider_clean = payload.provider.strip().lower()
    if provider_clean not in {"demo", "live"}:
        raise HTTPException(status_code=400, detail="Provider must be 'demo' or 'live'.")

    part = PartInput(row_number=1, part_number=part_no, description=payload.description.strip())
    country_list = _parse_countries(payload.countries)
    result, was_cached = _research_single(part, country_list, provider_clean, payload.refresh)
    storage.log_action(username, "web_lookup", part_no, f"provider={provider_clean}")

    show_sensitive = can_view_sensitive(role)
    sensitive = storage.get_sensitive(result.part_number) if show_sensitive else None
    return {
        "cached": was_cached,
        "part": result.model_dump(),
        "show_sensitive": show_sensitive,
        "sensitive": sensitive.model_dump() if sensitive else None,
    }


@app.post("/api/parts/{part_number}/findings/{finding_id}/review")
def review_finding(
    part_number: str,
    finding_id: str,
    payload: ReviewPayload,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    username, role = user
    if not can_review_findings(role):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role.value}' is not permitted to review findings.",
        )
    ok = storage.review_finding(part_number, finding_id, approve=payload.approve, reviewer=username)
    if not ok:
        raise HTTPException(
            status_code=404,
            detail=f"Finding '{finding_id}' on part '{part_number}' not found.",
        )
    return {
        "status": "approved" if payload.approve else "human_rejected",
        "part_number": part_number,
        "finding_id": finding_id,
        "reviewed_by": username,
    }


@app.post("/api/parts/{part_number}/ai-analyze")
def ai_market_analyze(
    part_number: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> dict[str, Any]:
    username, role = user
    if not can_run_research(role):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role.value}' is read-only and cannot trigger live AI analysis.",
        )
    saved = storage.get_part_result(part_number)
    desc = saved.original_description if saved else ""
    try:
        res = analyze_part_market(part_number, description=desc)
    except Exception as exc:
        # S3: Never expose raw exception text (could contain URL/headers/secrets)
        raise HTTPException(
            status_code=502,
            detail=f"Gemini live market analysis unavailable ({type(exc).__name__}). Check server configuration.",
        ) from exc
    storage.log_action(username, "gemini_market_analysis", part_number, f"sources={len(res.sources)}")
    return res.model_dump()


@app.get("/api/jobs/{job_id}/export/excel")
def download_job_excel(
    job_id: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> FileResponse:
    _, role = user
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Upload job not found.")
        part_numbers = list(job.get("part_numbers") or [])
        source_file = str(job.get("source_file") or "upload")
    results = [r for pn in part_numbers if (r := storage.get_part_result(pn)) is not None]
    if not results:
        raise HTTPException(status_code=400, detail="No researched parts available for this upload.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "admin" if can_view_sensitive(role) else "team"
    safe_stem = "".join(c for c in Path(source_file).stem if c.isalnum() or c in "-_ ")[:48].strip() or "upload"
    out_path = REPORTS_DIR / f"{safe_stem}_{suffix}.xlsx"
    export_excel(results, out_path, storage=storage, show_sensitive=can_view_sensitive(role))
    return FileResponse(
        out_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=out_path.name,
    )


@app.get("/api/jobs/{job_id}/export/pdf")
def download_job_pdf(
    job_id: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> FileResponse:
    _, role = user
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Upload job not found.")
        part_numbers = list(job.get("part_numbers") or [])
        source_file = str(job.get("source_file") or "upload")
    results = [r for pn in part_numbers if (r := storage.get_part_result(pn)) is not None]
    if not results:
        raise HTTPException(status_code=400, detail="No researched parts available for this upload.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "admin" if can_view_sensitive(role) else "team"
    out_path = REPORTS_DIR / f"{Path(source_file).stem}_{suffix}.pdf"
    export_pdf(results, out_path, storage=storage, show_sensitive=can_view_sensitive(role))
    return FileResponse(
        out_path,
        media_type="application/pdf",
        filename=out_path.name,
    )


@app.get("/api/parts/{part_number}/export/pdf")
def download_single_part_pdf(
    part_number: str,
    user: tuple[str, UserRole] = Depends(get_current_user),
) -> FileResponse:
    _, role = user
    result = storage.get_part_result(part_number)
    if not result:
        raise HTTPException(status_code=404, detail=f"Part '{part_number}' not found.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_pn = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in result.part_number)
    suffix = "admin" if can_view_sensitive(role) else "team"
    out_path = REPORTS_DIR / f"{safe_pn}_{suffix}.pdf"
    export_pdf([result], out_path, storage=storage, show_sensitive=can_view_sensitive(role))
    return FileResponse(
        out_path,
        media_type="application/pdf",
        filename=out_path.name,
    )


@app.get("/api/export/excel")
def download_excel(user: tuple[str, UserRole] = Depends(get_current_user)) -> FileResponse:
    _, role = user
    results = storage.list_part_results()
    if not results:
        raise HTTPException(status_code=400, detail="No researched parts available to export.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "admin" if can_view_sensitive(role) else "team"
    out_path = REPORTS_DIR / f"REL_Global_Intelligence_{suffix}.xlsx"
    export_excel(
        results,
        out_path,
        storage=storage,
        show_sensitive=can_view_sensitive(role),
    )
    return FileResponse(
        out_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=out_path.name,
    )


@app.get("/api/export/pdf")
def download_pdf(user: tuple[str, UserRole] = Depends(get_current_user)) -> FileResponse:
    _, role = user
    results = storage.list_part_results()
    if not results:
        raise HTTPException(status_code=400, detail="No researched parts available to export.")
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "admin" if can_view_sensitive(role) else "team"
    out_path = REPORTS_DIR / f"REL_Global_Intelligence_Report_{suffix}.pdf"
    export_pdf(
        results,
        out_path,
        storage=storage,
        show_sensitive=can_view_sensitive(role),
    )
    return FileResponse(
        out_path,
        media_type="application/pdf",
        filename=out_path.name,
    )


@app.get("/api/sample-excel")
def download_sample_excel() -> FileResponse:
    sample_path = PROJECT_ROOT / "sample_parts.xlsx"
    if not sample_path.exists():
        raise HTTPException(status_code=404, detail="sample_parts.xlsx not found.")
    return FileResponse(
        sample_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="sample_parts.xlsx",
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})
