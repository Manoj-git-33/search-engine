"""Typer CLI for REL Group - Global Intelligence Engine."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
import typer
import xlsxwriter
from rich.console import Console
from rich.progress import Progress
from rich.table import Table

load_dotenv()

from rel_engine.auth import can_review_findings, can_run_research, can_view_sensitive
from rel_engine.buyers import score_and_classify_buyers
from rel_engine.ingest import ingest_file
from rel_engine.models import PartInput, UserRole
from rel_engine.reports import export_excel, export_pdf, render_dashboard, render_part_detail
from rel_engine.research import get_provider
from rel_engine.storage import DEFAULT_DB_PATH, Storage
from rel_engine.verifier import build_part_result, verify_claims

app = typer.Typer(
    name="rel-engine",
    help="REL Group - Global Intelligence CLI Engine (Nayaruvi Technologies)",
    no_args_is_help=True,
)
console = Console()


def _resolve_role(storage: Storage, username: str, password: Optional[str]) -> UserRole:
    import os
    pw = password if password is not None else os.getenv("REL_PASSWORD")
    if not pw:
        pw = typer.prompt(f"Password for '{username}'", hide_input=True)
    role = storage.authenticate(username, pw)
    if role is None:
        console.print(f"[red]Authentication failed for user '{username}'.[/red]")
        raise typer.Exit(code=1)
    return role


@app.command("init-demo")
def init_demo(
    output: Path = typer.Option(Path("sample_parts.xlsx"), "--output", "-o", help="Path for sample Excel file"),
) -> None:
    """Create a sample Excel input file (with duplicates, missing fields, and sensitive columns) for CLI testing."""
    wb = xlsxwriter.Workbook(str(output))
    ws = wb.add_worksheet("Parts")
    headers = ["Part Number", "Description", "Cost", "Sales", "Bidder"]
    ws.write_row(0, 0, headers)
    rows = [
        ["SKF-6205-2RS", "Deep groove ball bearing 25x52x15mm", "9.50", "16.00", "Bidder-Alpha"],
        ["DELL-0X79H3", "PowerEdge R740 system board", "290.00", "450.00", "Bidder-Beta"],
        ["SIEMENS-6ES7214-1AG40-0XB0", "SIMATIC S7-1200 CPU 1214C", "410.00", "620.00", "Bidder-Gamma"],
        ["SKF-6205-2RS", "Duplicate entry to test validation", "9.50", "16.00", "Bidder-Alpha"],
        ["", "Missing part number row", "10.00", "20.00", "Bidder-Delta"],
        ["UNKNOWN-9999", "", "50.00", "80.00", "Bidder-Epsilon"],
    ]
    for idx, row in enumerate(rows, start=1):
        ws.write_row(idx, 0, row)
    wb.close()
    console.print(f"[green]Sample Excel created at:[/green] {output}")


@app.command("run")
def run_pipeline(
    file: Path = typer.Argument(..., help="Path to input .xlsx or .csv file"),
    countries: str = typer.Option("", "--countries", "-c", help="Optional comma-separated country codes to filter buyers (blank = all)"),
    provider: str = typer.Option("demo", "--provider", "-p", help="Research provider: 'demo' or 'live'"),
    user: str = typer.Option("analyst", "--user", "-u", help="Username running the job"),
    password: Optional[str] = typer.Option(None, "--password", help="Optional password check"),
    refresh: bool = typer.Option(False, "--refresh", help="Force fresh web search even if part is already saved"),
    out_dir: Path = typer.Option(Path("reports"), "--out-dir", "-o", help="Directory for auto-generated Excel report"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Upload/ingest an Excel or CSV file and run the 5-step intelligence pipeline."""
    storage = Storage(db_path)
    role = _resolve_role(storage, user, password)
    if not can_run_research(role):
        console.print(f"[red]Role '{role.value}' is not permitted to run research.[/red]")
        raise typer.Exit(code=1)

    ingest = ingest_file(file)
    console.print(
        f"[bold]Ingested:[/bold] {ingest.source_file} | "
        f"Rows: {ingest.total_rows} | Valid unique parts: {len(ingest.valid_parts)} | "
        f"Issues: {len(ingest.issues)}"
    )
    if ingest.sensitive_columns_detected:
        console.print(
            f"[yellow]Sensitive columns isolated (admin-only, excluded from searches):[/yellow] "
            f"{', '.join(ingest.sensitive_columns_detected)}"
        )
    for issue in ingest.issues:
        console.print(f"  [yellow]- {issue.message}[/yellow]")

    country_list = [c.strip().upper() for c in countries.split(",") if c.strip()]
    run_id = storage.record_run(ingest, user, country_list, provider)
    res_provider = get_provider(provider)

    results = []
    with Progress() as progress:
        task = progress.add_task("Researching parts...", total=len(ingest.valid_parts))
        for part in ingest.valid_parts:
            from rel_engine.storage import is_result_fresh
            storage.merge_sensitive(part.part_number, part.sensitive)
            cached = None if refresh else storage.get_part_result(part.part_number)
            if cached is not None and is_result_fresh(cached, max_age_days=7):
                is_demo_cached = any("example.com" in (u or "") for u in cached.details.source_urls)
                if not (provider.lower() == "live" and is_demo_cached):
                    results.append(cached)
                    progress.advance(task)
                    continue
            if hasattr(res_provider, "brand_domains"):
                res_provider.brand_domains = storage.list_brand_domains()
            raw_claims, pages = res_provider.research_part(part, country_list)
            verified, rejected, conflicts = verify_claims(
                part.part_number, part.description, raw_claims, pages
            )
            part_res = build_part_result(
                part.part_number, part.description, verified, rejected, conflicts
            )
            part_res.buyers = score_and_classify_buyers(
                verified, part_res.machines, country_list
            )
            part_res.dynamic_product = getattr(res_provider, "_last_dynamic_product", None)
            for b_name, b_dom in (getattr(res_provider, "_learned_brand_domains", None) or {}).items():
                storage.save_brand_domain(b_name, b_dom)
            storage.save_part_result(part_res)
            results.append(part_res)
            progress.advance(task)

    console.print(f"[green]Run #{run_id} complete.[/green]")
    render_dashboard(results)
    xlsx_path = export_excel(
        results,
        out_dir / f"{file.stem}_report.xlsx",
        storage=storage,
        show_sensitive=can_view_sensitive(role),
    )
    console.print(f"[green]Excel report automatically generated:[/green] {xlsx_path}")


@app.command("dashboard")
def dashboard(
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Show the live CLI dashboard from saved shared knowledge."""
    storage = Storage(db_path)
    results = storage.list_part_results()
    if not results:
        console.print("[yellow]No researched parts found yet. Run `rel-engine run <file>` first.[/yellow]")
        return
    render_dashboard(results)


@app.command("search")
def search(
    part: Optional[str] = typer.Option(None, "--part", help="Filter by part number substring"),
    company: Optional[str] = typer.Option(None, "--company", help="Filter by supplier or buyer company"),
    country: Optional[str] = typer.Option(None, "--country", help="Filter by country code"),
    buyer_type: Optional[str] = typer.Option(None, "--buyer-type", help="Confirmed, Probable, or Potential"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Search and filter saved research results."""
    storage = Storage(db_path)
    results = storage.list_part_results()

    if part:
        results = [r for r in results if part.lower() in r.part_number.lower()]
    if country:
        c_low = country.lower()
        results = [
            r for r in results
            if any(s.country.lower() == c_low for s in r.suppliers)
            or any(b.country.lower() == c_low for b in r.buyers)
        ]
    if company:
        comp_low = company.lower()
        results = [
            r for r in results
            if any(comp_low in s.supplier_name.lower() for s in r.suppliers)
            or any(comp_low in b.company_name.lower() for b in r.buyers)
        ]
    if buyer_type:
        bt_low = buyer_type.lower()
        results = [
            r for r in results
            if any(b.buyer_type.value.lower() == bt_low for b in r.buyers)
        ]

    if not results:
        console.print("[yellow]No matching results found.[/yellow]")
        return
    render_dashboard(results)


@app.command("inspect")
def inspect_part(
    part_number: str = typer.Argument(..., help="Part number to inspect"),
    user: str = typer.Option("analyst", "--user", "-u", help="Username viewing the part"),
    password: Optional[str] = typer.Option(None, "--password", help="Optional password check"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Inspect full source-backed details, suppliers, buyers, and conflicts for one part."""
    storage = Storage(db_path)
    role = _resolve_role(storage, user, password)
    result = storage.get_part_result(part_number)
    if not result:
        console.print(f"[red]Part '{part_number}' not found in database.[/red]")
        raise typer.Exit(code=1)

    sensitive = storage.get_sensitive(result.part_number) if can_view_sensitive(role) else None
    render_part_detail(result, sensitive=sensitive, show_sensitive=can_view_sensitive(role))


@app.command("review")
def review(
    part_number: str = typer.Argument(..., help="Part number"),
    finding_id: str = typer.Argument(..., help="Finding ID (e.g. F-001)"),
    approve: bool = typer.Option(True, "--approve/--reject", help="Approve or reject this finding"),
    user: str = typer.Option("analyst", "--user", "-u", help="Reviewer username"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Approve or reject a finding after checking its source."""
    storage = Storage(db_path)
    role = _resolve_role(storage, user, None)
    if not can_review_findings(role):
        console.print(f"[red]Role '{role.value}' cannot review findings.[/red]")
        raise typer.Exit(code=1)

    ok = storage.review_finding(part_number, finding_id, approve=approve, reviewer=user)
    if not ok:
        console.print(f"[red]Finding '{finding_id}' on '{part_number}' not found.[/red]")
        raise typer.Exit(code=1)
    verdict = "approved" if approve else "rejected"
    console.print(f"[green]Finding {finding_id} on {part_number} marked as {verdict}.[/green]")


@app.command("export")
def export_report(
    fmt: str = typer.Option("both", "--format", "-f", help="Export format: excel, pdf, or both"),
    out_dir: Path = typer.Option(Path("reports"), "--out-dir", "-o", help="Output directory"),
    user: str = typer.Option("analyst", "--user", "-u", help="Username exporting (admin includes Cost/sales)"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Export intelligence results to Excel and/or PDF."""
    storage = Storage(db_path)
    role = _resolve_role(storage, user, None)
    results = storage.list_part_results()
    if not results:
        console.print("[yellow]No results to export. Run `rel-engine run <file>` first.[/yellow]")
        raise typer.Exit(code=1)

    fmt_low = fmt.lower()
    if fmt_low in ("excel", "xlsx", "both"):
        xlsx_path = export_excel(
            results,
            out_dir / "rel_intelligence_report.xlsx",
            storage=storage,
            show_sensitive=can_view_sensitive(role),
        )
        console.print(f"[green]Excel exported:[/green] {xlsx_path}")
    if fmt_low in ("pdf", "both"):
        pdf_path = export_pdf(results, out_dir / "rel_intelligence_report.pdf")
        console.print(f"[green]PDF exported:[/green] {pdf_path}")


@app.command("lookup")
def lookup_part(
    part_number: str = typer.Argument(..., help="Single part number to search and verify"),
    description: str = typer.Option("", "--desc", "-d", help="Optional short part description"),
    countries: str = typer.Option("", "--countries", "-c", help="Optional comma-separated country codes to filter buyers (blank = all)"),
    provider: str = typer.Option("demo", "--provider", "-p", help="Research provider: 'demo' or 'live'"),
    user: str = typer.Option("analyst", "--user", "-u", help="Username running the lookup"),
    refresh: bool = typer.Option(False, "--refresh", help="Force fresh web search instead of reusing saved knowledge"),
    out_dir: Path = typer.Option(Path("reports"), "--out-dir", "-o", help="Directory for auto-generated Excel report"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """Search, verify, and display intelligence for a single part number and auto-generate its Excel report."""
    storage = Storage(db_path)
    role = _resolve_role(storage, user, None)
    if not can_run_research(role):
        console.print(f"[red]Role '{role.value}' is not permitted to run research.[/red]")
        raise typer.Exit(code=1)

    country_list = [c.strip().upper() for c in countries.split(",") if c.strip()]
    part = PartInput(row_number=1, part_number=part_number.strip(), description=description.strip())

    cached = None if refresh else storage.get_part_result(part.part_number)
    if cached is not None:
        console.print(
            f"[green]Loaded saved shared knowledge for '{part.part_number}' "
            "(pass --refresh for a fresh Google search).[/green]"
        )
        part_res = cached
    else:
        res_provider = get_provider(provider)
        console.print(f"[bold cyan]Searching '{part.part_number}' using provider '{provider}'...[/bold cyan]")
        if hasattr(res_provider, "brand_domains"):
            res_provider.brand_domains = storage.list_brand_domains()
        raw_claims, pages = res_provider.research_part(part, country_list)
        verified, rejected, conflicts = verify_claims(
            part.part_number, part.description, raw_claims, pages
        )
        part_res = build_part_result(
            part.part_number, part.description, verified, rejected, conflicts
        )
        part_res.buyers = score_and_classify_buyers(verified, part_res.machines, country_list)
        part_res.dynamic_product = getattr(res_provider, "_last_dynamic_product", None)
        for b_name, b_dom in (getattr(res_provider, "_learned_brand_domains", None) or {}).items():
            storage.save_brand_domain(b_name, b_dom)
        storage.save_part_result(part_res)

    sensitive = storage.get_sensitive(part_res.part_number) if can_view_sensitive(role) else None
    render_part_detail(part_res, sensitive=sensitive, show_sensitive=can_view_sensitive(role))

    safe_pn = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in part_res.part_number)
    xlsx_path = export_excel(
        [part_res],
        out_dir / f"{safe_pn}_report.xlsx",
        storage=storage,
        show_sensitive=can_view_sensitive(role),
    )
    console.print(f"[green]Excel report automatically generated:[/green] {xlsx_path}")


@app.command("users")
def list_users(
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path"),
) -> None:
    """List local user accounts and their roles."""
    storage = Storage(db_path)
    table = Table(title="REL Engine Users")
    table.add_column("Username")
    table.add_column("Role")
    table.add_column("Created At")
    for u in storage.list_users():
        table.add_row(u["username"], u["role"], u["created_at"])
    console.print(table)
