"""SQLite persistence for shared team knowledge, RBAC users, and audit logs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
import sqlite3
from pathlib import Path
from typing import Optional

from rel_engine.auth import hash_password, verify_password
from rel_engine.models import (
    IngestResult,
    PartResearchResult,
    SensitiveRecord,
    UserRole,
    VerificationStatus,
    utc_now_iso,
)

DEFAULT_DB_PATH = Path(".rel_engine") / "rel_engine.db"


def is_result_fresh(result: PartResearchResult, max_age_days: int = 7) -> bool:
    """Return True if a cached part result is within the 7-day price/stock freshness window."""
    if not result.updated_at:
        return False
    try:
        ts = datetime.fromisoformat(result.updated_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    age_days = (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0
    return age_days <= max_age_days


class Storage:
    """Local SQLite store for REL Engine shared knowledge and governance."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_default_users()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_file TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    countries TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    total_rows INTEGER NOT NULL,
                    valid_count INTEGER NOT NULL,
                    issues_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS parts (
                    part_number TEXT PRIMARY KEY,
                    original_description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sensitive_data (
                    part_number TEXT PRIMARY KEY,
                    sensitive_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS brand_domains (
                    brand TEXT PRIMARY KEY,
                    official_domain TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def _seed_default_users(self) -> None:
        import os
        defaults = [
            ("admin", os.getenv("REL_ADMIN_PASSWORD") or "admin123", UserRole.ADMIN.value),
            ("analyst", os.getenv("REL_ANALYST_PASSWORD") or "analyst123", UserRole.ANALYST.value),
            ("viewer", os.getenv("REL_VIEWER_PASSWORD") or "viewer123", UserRole.VIEWER.value),
        ]
        with self._connect() as conn:
            for username, pw, role in defaults:
                existing = conn.execute(
                    "SELECT username FROM users WHERE username = ?", (username,)
                ).fetchone()
                if not existing:
                    conn.execute(
                        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                        (username, hash_password(pw), role, utc_now_iso()),
                    )

    def create_user(self, username: str, password: str, role: UserRole) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                (username, hash_password(password), role.value, utc_now_iso()),
            )

    def authenticate(self, username: str, password: str) -> Optional[UserRole]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT password_hash, role FROM users WHERE username = ?", (username,)
            ).fetchone()
        if not row:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        return UserRole(row["role"])

    def get_user_role(self, username: str) -> Optional[UserRole]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT role FROM users WHERE username = ?", (username,)
            ).fetchone()
        return UserRole(row["role"]) if row else None

    def list_users(self) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT username, role, created_at FROM users ORDER BY username"
            ).fetchall()
        return [dict(r) for r in rows]

    def record_run(
        self,
        ingest: IngestResult,
        created_by: str,
        countries: list[str],
        provider: str,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO runs (
                    source_file, created_by, countries, provider,
                    total_rows, valid_count, issues_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ingest.source_file,
                    created_by,
                    ",".join(countries),
                    provider,
                    ingest.total_rows,
                    len(ingest.valid_parts),
                    json.dumps([i.model_dump() for i in ingest.issues]),
                    utc_now_iso(),
                ),
            )
            run_id = int(cur.lastrowid)
        self.log_action(created_by, "run_started", f"run:{run_id}", ingest.source_file)
        return run_id

    def merge_sensitive(self, part_number: str, record: SensitiveRecord) -> None:
        """S6: Update only non-empty incoming commercial fields so analyst uploads never wipe admin Cost/Sales."""
        existing = self.get_sensitive(part_number)
        if existing is None:
            self.save_sensitive(part_number, record)
            return
        merged_extra = dict(existing.extra or {})
        for k, v in (record.extra or {}).items():
            if v not in (None, ""):
                merged_extra[k] = v
        merged = SensitiveRecord(
            cost=record.cost if record.cost not in (None, "") else existing.cost,
            sales=record.sales if record.sales not in (None, "") else existing.sales,
            bidder=record.bidder if record.bidder not in (None, "") else existing.bidder,
            extra=merged_extra,
        )
        self.save_sensitive(part_number, merged)

    def save_sensitive(self, part_number: str, sensitive: SensitiveRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sensitive_data (part_number, sensitive_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(part_number) DO UPDATE SET
                    sensitive_json = excluded.sensitive_json,
                    updated_at = excluded.updated_at
                """,
                (part_number, sensitive.model_dump_json(), utc_now_iso()),
            )

    def get_sensitive(self, part_number: str) -> Optional[SensitiveRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT sensitive_json FROM sensitive_data WHERE part_number = ?",
                (part_number,),
            ).fetchone()
        if not row:
            return None
        return SensitiveRecord.model_validate_json(row["sensitive_json"])

    def save_part_result(self, result: PartResearchResult) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO parts (part_number, original_description, status, result_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(part_number) DO UPDATE SET
                    original_description = excluded.original_description,
                    status = excluded.status,
                    result_json = excluded.result_json,
                    updated_at = excluded.updated_at
                """,
                (
                    result.part_number,
                    result.original_description,
                    result.status,
                    result.model_dump_json(),
                    result.updated_at,
                ),
            )

    def get_part_result(self, part_number: str) -> Optional[PartResearchResult]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM parts WHERE UPPER(part_number) = UPPER(?)",
                (part_number,),
            ).fetchone()
        if not row:
            return None
        return PartResearchResult.model_validate_json(row["result_json"])

    def list_part_results(self) -> list[PartResearchResult]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT result_json FROM parts ORDER BY updated_at DESC"
            ).fetchall()
        return [PartResearchResult.model_validate_json(r["result_json"]) for r in rows]

    def review_finding(
        self,
        part_number: str,
        finding_id: str,
        approve: bool,
        reviewer: str,
    ) -> bool:
        """Approve or reject a specific finding on a part."""
        result = self.get_part_result(part_number)
        if not result:
            return False

        updated = False
        new_status = VerificationStatus.APPROVED if approve else VerificationStatus.HUMAN_REJECTED
        now = utc_now_iso()

        for finding in result.findings:
            if finding.finding_id == finding_id:
                finding.status = new_status
                finding.reviewed_by = reviewer
                finding.reviewed_at = now
                updated = True
                break

        if updated:
            # M8: Rebuild derived fields excluding human-rejected findings, preserving original research date
            orig_updated_at = result.updated_at
            from rel_engine.verifier import build_part_result
            active_findings = [f for f in result.findings if f.status != VerificationStatus.HUMAN_REJECTED]
            rejected_findings = [f for f in result.findings if f.status == VerificationStatus.HUMAN_REJECTED]
            rebuilt = build_part_result(
                result.part_number,
                result.original_description,
                active_findings,
                rejected_findings,
                result.conflicts,
            )
            rebuilt.buyers = [
                b for b in result.buyers
                if not any(
                    f.category == "buyer" and f.evidence.source_url == b.source_url and str(f.value.get("company_name", "") if isinstance(f.value, dict) else f.value).lower() == b.company_name.lower()
                    for f in rejected_findings
                )
            ]
            rebuilt.findings = result.findings
            rebuilt.dynamic_product = result.dynamic_product
            rebuilt.updated_at = orig_updated_at
            self.save_part_result(rebuilt)
            self.log_action(
                reviewer,
                "approve_finding" if approve else "reject_finding",
                f"{part_number}:{finding_id}",
                f"status={new_status.value}",
            )
        return updated

    def save_brand_domain(self, brand: str, official_domain: str, source_url: str = "") -> None:
        """Persist a dynamically discovered official brand website so future lookups search it first."""
        b = (brand or "").strip().lower()
        dom = (official_domain or "").strip().lower()
        if not b or not dom:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO brand_domains (brand, official_domain, source_url, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(brand) DO UPDATE SET
                    official_domain = excluded.official_domain,
                    source_url = excluded.source_url,
                    updated_at = excluded.updated_at
                """,
                (b, dom, source_url, utc_now_iso()),
            )

    def get_brand_domain(self, brand: str) -> Optional[str]:
        b = (brand or "").strip().lower()
        if not b:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT official_domain FROM brand_domains WHERE brand = ?", (b,)
            ).fetchone()
        return str(row["official_domain"]) if row else None

    def list_brand_domains(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT brand, official_domain FROM brand_domains").fetchall()
        return {str(r["brand"]): str(r["official_domain"]) for r in rows}

    def log_action(self, actor: str, action: str, target: str, details: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (actor, action, target, details, created_at) VALUES (?, ?, ?, ?, ?)",
                (actor, action, target, details, utc_now_iso()),
            )
