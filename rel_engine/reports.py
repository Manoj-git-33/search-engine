"""CLI dashboard rendering and Excel/PDF report exports."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table as RLTable,
    TableStyle,
)
import xlsxwriter
from xlsxwriter.exceptions import FileCreateError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from rel_engine.models import BuyerType, PartResearchResult, SensitiveRecord

if TYPE_CHECKING:
    from rel_engine.storage import Storage

console = Console()


def compute_market_view(results: list[PartResearchResult]) -> list[dict[str, object]]:
    """Aggregate suppliers and buyers by country."""
    countries: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "suppliers": 0,
            "buyers": 0,
            "confirmed": 0,
            "probable": 0,
            "potential": 0,
        }
    )
    for r in results:
        for s in r.suppliers:
            countries[s.country]["suppliers"] += 1
        for b in r.buyers:
            countries[b.country]["buyers"] += 1
            if b.buyer_type == BuyerType.CONFIRMED:
                countries[b.country]["confirmed"] += 1
            elif b.buyer_type == BuyerType.PROBABLE:
                countries[b.country]["probable"] += 1
            else:
                countries[b.country]["potential"] += 1

    rows = []
    for country in sorted(countries):
        stats = countries[country]
        rows.append({"country": country, **stats})
    return rows


def render_dashboard(results: list[PartResearchResult]) -> None:
    """Render Rich CLI dashboard summary, parts table, and market view."""
    total_parts = len(results)
    in_progress = sum(1 for r in results if r.status == "in_progress")
    total_suppliers = sum(len(r.suppliers) for r in results)
    total_buyers = sum(len(r.buyers) for r in results)
    total_conflicts = sum(len(r.conflicts) for r in results)
    total_rejected = sum(len(r.rejected_claims) for r in results)

    summary = (
        f"[bold cyan]Parts Researched:[/bold cyan] {total_parts}  |  "
        f"[bold yellow]In Progress:[/bold yellow] {in_progress}  |  "
        f"[bold green]Suppliers Found:[/bold green] {total_suppliers}  |  "
        f"[bold magenta]Possible Buyers:[/bold magenta] {total_buyers}  |  "
        f"[bold red]Conflicts:[/bold red] {total_conflicts}  |  "
        f"[dim]Rejected (Unverified): {total_rejected}[/dim]"
    )
    console.print(Panel(summary, title="REL Group - Global Intelligence Dashboard", expand=False))

    parts_table = Table(title="Parts Overview", show_lines=True)
    parts_table.add_column("Part Number", style="bold cyan")
    parts_table.add_column("Product Name")
    parts_table.add_column("Manufacturer (Separate)")
    parts_table.add_column("In Production")
    parts_table.add_column("Suppliers", justify="right")
    parts_table.add_column("Buyers", justify="right")
    parts_table.add_column("Conflicts", justify="right")

    for r in results:
        mfg = f"{r.manufacturer.name} ({r.manufacturer.country})" if r.manufacturer.name != "Not found" else "Not found"
        parts_table.add_row(
            r.part_number,
            r.details.product_name,
            mfg,
            r.details.in_production,
            str(len(r.suppliers)),
            str(len(r.buyers)),
            str(len(r.conflicts)),
        )
    console.print(parts_table)

    market = compute_market_view(results)
    if market:
        mkt_table = Table(title="Market View by Country")
        mkt_table.add_column("Country", style="bold")
        mkt_table.add_column("Suppliers", justify="right")
        mkt_table.add_column("Total Buyers", justify="right")
        mkt_table.add_column("Confirmed", justify="right", style="green")
        mkt_table.add_column("Probable", justify="right", style="yellow")
        mkt_table.add_column("Potential", justify="right", style="cyan")
        for m in market:
            mkt_table.add_row(
                str(m["country"]),
                str(m["suppliers"]),
                str(m["buyers"]),
                str(m["confirmed"]),
                str(m["probable"]),
                str(m["potential"]),
            )
        console.print(mkt_table)


def render_part_detail(
    result: PartResearchResult,
    sensitive: Optional[SensitiveRecord] = None,
    show_sensitive: bool = False,
) -> None:
    """Render full source-backed details for a single part."""
    console.print(
        Panel(
            f"[bold]Part:[/bold] {result.part_number}\n"
            f"[bold]Product Name:[/bold] {result.details.product_name}\n"
            f"[bold]Type:[/bold] {result.details.part_type}\n"
            f"[bold]Specifications:[/bold] {result.details.specifications}\n"
            f"[bold]Uses:[/bold] {result.details.uses}\n"
            f"[bold]In Production:[/bold] {result.details.in_production}\n"
            f"[bold]Matching Numbers:[/bold] {', '.join(result.matching_numbers) or 'Not found'}\n"
            f"[bold]Original Manufacturer (OEM):[/bold] {result.manufacturer.name} | {result.manufacturer.country} | {result.manufacturer.website}\n"
            f"[bold]Compatible / 3rd-Party Makers:[/bold] {', '.join(result.compatible_manufacturers) or 'None found'}\n"
            f"[bold]Source Breakdown:[/bold] {len(result.findings)} raw claims | {result.unique_urls_count} unique URLs | "
            f"{result.independent_sources_count} unique domains | {result.independent_confirmations_count} domain-level claim groups\n"
            f"[bold]Conflicts Detected:[/bold] {len(result.conflicts)}",
            title=f"Part Intelligence: {result.part_number}",
        )
    )

    if show_sensitive and sensitive is not None:
        console.print(
            Panel(
                f"[bold red]Admin-Only Commercial Data (Never used in web searches):[/bold red]\n"
                f"Cost: {sensitive.cost or 'N/A'} | Sales: {sensitive.sales or 'N/A'} | Bidder: {sensitive.bidder or 'N/A'}",
                title="Protected Internal Data",
                border_style="red",
            )
        )

    sup_table = Table(title="Distributors & Resellers (Separate from OEM & Compatible Makers)", show_lines=True)
    sup_table.add_column("Supplier")
    sup_table.add_column("Country")
    sup_table.add_column("Asking Price")
    sup_table.add_column("Condition")
    sup_table.add_column("Stock")
    sup_table.add_column("Source URL")
    for s in result.suppliers:
        sup_table.add_row(s.supplier_name, s.country, s.asking_price, s.condition, s.stock, s.source_url)
    console.print(sup_table)

    if result.buyers:
        buyer_table = Table(title="Possible Buyers (Ranked by Score)", show_lines=True)
        buyer_table.add_column("Company", style="bold")
        buyer_table.add_column("Country")
        buyer_table.add_column("Buyer Type")
        buyer_table.add_column("Score", justify="right")
        buyer_table.add_column("Reasons")
        buyer_table.add_column("Proof & Source")
        for b in result.buyers:
            buyer_table.add_row(
                b.company_name,
                b.country,
                b.buyer_type.value,
                str(b.score),
                "; ".join(b.reasons),
                f"{b.proof_snippet}\n({b.source_url})",
            )
        console.print(buyer_table)
    else:
        console.print(
            Panel(
                "Confirmed buyers: 0\n"
                "Probable buyers: 0\n"
                "Potential industry buyers: 0\n"
                "[yellow]Buyer evidence: Insufficient[/yellow] (no verified public procurement or usage proof found for this part).",
                title="Possible Buyers",
                border_style="yellow",
            )
        )

    if result.alternatives:
        alt_table = Table(title="Alternative / Equivalent Parts")
        alt_table.add_column("Part Number")
        alt_table.add_column("Manufacturer")
        alt_table.add_column("Reason")
        alt_table.add_column("Source URL")
        for a in result.alternatives:
            alt_table.add_row(a.part_number, a.manufacturer, a.reason, a.source_url)
        console.print(alt_table)

    if result.conflicts:
        conf_table = Table(title="Source Conflicts (Both Shown)", border_style="yellow")
        conf_table.add_column("Field")
        conf_table.add_column("Claimed Value")
        conf_table.add_column("Source URL")
        for c in result.conflicts:
            for cl in c.claims:
                conf_table.add_row(c.field_name, str(cl.value), cl.evidence.source_url)
        console.print(conf_table)

    if result.findings:
        f_table = Table(title="Findings (For Human Review)")
        f_table.add_column("ID")
        f_table.add_column("Category")
        f_table.add_column("Field")
        f_table.add_column("Authority")
        f_table.add_column("Status")
        f_table.add_column("Source URL")
        for f in result.findings:
            f_table.add_row(
                f.finding_id,
                f.category,
                f.field_name,
                f.evidence.authority_tier.value,
                f.status.value,
                f.evidence.source_url,
            )
        console.print(f_table)

    if result.rejected_claims:
        rej_table = Table(title="Rejected Unverified Claims", border_style="red")
        rej_table.add_column("ID")
        rej_table.add_column("Category")
        rej_table.add_column("Reason")
        for rj in result.rejected_claims:
            rej_table.add_row(rj.finding_id, rj.category, rj.rejection_reason or "Rejected")
        console.print(rej_table)


REL_SUMMARY_HEADERS = [
    "S no",
    "Part no",
    "Description",
    "QTY",
    "Cost",
    "sales",
    "Alternative hp part no or product no",
    "Relevant manufacturing part",
    "Manufacturer",
    "Where the part is used",
    "Market resale value",
    "Largest buyer of this particular part upto 10 with their contact (email or phone)",
    "Total sales of 6,3,last month region wise (americans,europe,asia)",
]


def _parse_supplier_prices(result: PartResearchResult) -> list[tuple[float, str, str]]:
    prices: list[tuple[float, str, str]] = []
    for s in result.suppliers:
        raw = s.asking_price or ""
        if "unavailable" in raw.lower() or "not found" in raw.lower():
            continue
        num_str = re.sub(r"[^0-9.]", "", raw)
        if num_str:
            try:
                val = float(num_str)
                if val > 0:
                    prices.append((val, raw, s.supplier_name))
            except ValueError:
                continue
    prices.sort(key=lambda x: x[0])
    return prices


def _format_resale_value(result: PartResearchResult) -> str:
    prices = _parse_supplier_prices(result)
    if not prices:
        return "Not found"
    if len(prices) == 1:
        return f"{prices[0][1]} (1 supplier)"
    return f"{prices[0][1]} - {prices[-1][1]} ({len(prices)} suppliers)"


def _public_stock_summary(result: PartResearchResult) -> str:
    stocks = [
        f"{s.stock} ({s.supplier_name})"
        for s in result.suppliers
        if s.stock and s.stock.lower() != "not found"
    ]
    return " | ".join(stocks) if stocks else "Not found on public listings"


def map_country_to_region(country: str) -> str:
    """Map country code/name to Americas, Europe, Asia, or Other (per Build Blueprint)."""
    c = (country or "").strip().upper()
    if c in {"US", "USA", "CA", "CANADA", "MX", "MEXICO", "BR", "BRAZIL"}:
        return "Americas"
    if c in {"UK", "GB", "DE", "FR", "NL", "BE", "IT", "ES", "CZ", "PL", "SE", "NO", "RO", "LT", "EU", "EUROPE"}:
        return "Europe"
    if c in {"IN", "INDIA", "SG", "SINGAPORE", "JP", "JAPAN", "CN", "CHINA", "KR", "KOREA", "AE", "UAE", "TW", "MY"}:
        return "Asia"
    return "Other"


def _regional_presence_summary(result: PartResearchResult) -> str:
    """Count public supplier/source presence by region (Americas, Europe, Asia)."""
    americas, europe, asia = 0, 0, 0
    eu_tlds = (".uk", ".eu", ".de", ".lt", ".nl", ".no", ".be", ".fr", ".ru", ".cz", ".ro")
    asia_tlds = (".in", ".ae", ".sg", ".jp", ".cn", ".kr")
    for u in result.details.source_urls:
        low = u.lower()
        if any(t in low for t in eu_tlds):
            europe += 1
        elif any(t in low for t in asia_tlds):
            asia += 1
        else:
            americas += 1
    return (
        f"Public listings by region — Americas: {americas}, Europe: {europe}, Asia: {asia} "
        "(Exact 6/3/1-month unit sales volume not published on public web)"
    )


def build_rel_summary_rows(
    results: list[PartResearchResult],
    storage: Optional["Storage"] = None,
    show_sensitive: bool = False,
) -> list[list[object]]:
    """Build the 13 requested REL Summary fields for each researched part."""
    rows: list[list[object]] = []
    for idx, r in enumerate(results, start=1):
        sens = storage.get_sensitive(r.part_number) if storage is not None else None
        prices = _parse_supplier_prices(r)
        internal_qty = (sens.extra.get("QTY") or sens.extra.get("qty")) if sens else None
        qty_val = internal_qty or _public_stock_summary(r)
        if show_sensitive and sens is not None and (sens.cost or sens.sales):
            cost_val = sens.cost or (f"{prices[0][1]} (Lowest public)" if prices else "Not found")
            sales_val = sens.sales or (f"{prices[-1][1]} (Highest public)" if prices else "Not found")
        elif sens is not None and (sens.cost or sens.sales):
            cost_val = "Restricted (Admin only)"
            sales_val = "Restricted (Admin only)"
        else:
            if prices:
                cost_lines = [f"{sup}: {raw_p}" for _, raw_p, sup in prices]
                cost_val = "\n".join(cost_lines)
            else:
                cost_val = "Not found"
            sold_notes = [
                f"{s.condition} @ {s.asking_price} ({s.supplier_name})"
                for s in r.suppliers
                if s.condition and ("sold" in s.condition.lower() or "procured" in s.condition.lower())
            ]
            if sold_notes:
                sales_val = " | ".join(sold_notes)
            elif prices:
                active_lines = [f"{sup}: {raw_p}" for _, raw_p, sup in prices[:5]]
                sales_val = "Unit sales volume: Not published by OEM\nActive selling listings:\n" + "\n".join(active_lines)
            else:
                sales_val = "Unit sales volume: Not published by OEM"

        base_name = r.details.product_name if r.details.product_name != "Not found" else (r.original_description or "Not found")
        specs = r.details.specifications if r.details.specifications != "Not found" else ""
        if specs and specs.lower() not in base_name.lower():
            desc_val = f"{base_name}\nSpecs: {specs}"
        else:
            desc_val = base_name
        alt_parts = [a.part_number for a in r.alternatives] + r.matching_numbers
        alt_str = ", ".join(dict.fromkeys(alt_parts)) if alt_parts else "Not found"
        mfg_parts = r.compatible_manufacturers or r.matching_numbers
        mfg_part_str = ", ".join(mfg_parts) if mfg_parts else "Not found"
        mfg_name = r.manufacturer.name if r.manufacturer.name != "Not found" else "Not found"
        if r.machines:
            used_in = ", ".join(dict.fromkeys(r.machines[:6]))
        elif r.details.uses != "Not found":
            used_in = r.details.uses
        else:
            used_in = "Not found"
        resale_str = _format_resale_value(r)

        if r.buyers:
            buyer_lines = [
                f"{b.company_name} ({b.buyer_type.value}, Score {b.score}, "
                f"{next((m for m in b.machines_linked if m.startswith('Contact:')), 'Contact: Not found')} - {b.source_url})"
                for b in r.buyers[:10]
            ]
            buyers_str = "\n".join(buyer_lines)
        elif r.suppliers:
            dealer_lines = [f"{s.supplier_name} (Source: {s.source_url})" for s in r.suppliers[:10]]
            buyers_str = (
                "Private End-Buyers: Not publicly disclosed\n"
                "Active Dealers/Brokers handling this part:\n" + "\n".join(dealer_lines)
            )
        else:
            buyers_str = "Not found (Insufficient public buyer/contact evidence)"

        regional_sales_str = _regional_presence_summary(r)
        rows.append([
            idx,
            r.part_number,
            desc_val,
            qty_val,
            cost_val,
            sales_val,
            alt_str,
            mfg_part_str,
            mfg_name,
            used_in,
            resale_str,
            buyers_str,
            regional_sales_str,
        ])
    return rows


def export_excel(
    results: list[PartResearchResult],
    output_path: str | Path,
    storage: Optional["Storage"] = None,
    show_sensitive: bool = False,
) -> Path:
    """Export REL Summary (13 requested columns) plus detailed Parts, Suppliers, Buyers, Market View, Alternatives, and Conflicts sheets."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(out), {"strings_to_urls": False})
    header_fmt = wb.add_format({
        "bold": True,
        "bg_color": "#1F4E78",
        "font_color": "#FFFFFF",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "center",
        "border": 1,
    })
    cell_fmt = wb.add_format({
        "text_wrap": True,
        "valign": "top",
        "border": 1,
    })
    alt_cell_fmt = wb.add_format({
        "text_wrap": True,
        "valign": "top",
        "border": 1,
        "bg_color": "#F4F7FA",
    })
    center_fmt = wb.add_format({
        "text_wrap": True,
        "valign": "top",
        "align": "center",
        "border": 1,
    })

    # 0. REL Summary (User's requested 13-column format)
    ws_rel = wb.add_worksheet("REL Summary")
    ws_rel.set_row(0, 38)
    rel_widths = [7, 18, 36, 32, 30, 34, 28, 24, 28, 36, 26, 48, 44]
    for col, (h, w) in enumerate(zip(REL_SUMMARY_HEADERS, rel_widths)):
        ws_rel.set_column(col, col, w)
        ws_rel.write(0, col, h, header_fmt)
    summary_rows = build_rel_summary_rows(results, storage=storage, show_sensitive=show_sensitive)
    for idx, row_values in enumerate(summary_rows, start=1):
        row_fmt = alt_cell_fmt if idx % 2 == 0 else cell_fmt
        # Auto-fit row height so wrapped text (and multi-line rates) is never clipped
        max_lines = 1
        for val, col_w in zip(row_values, rel_widths):
            s_val = str(val)
            explicit_lines = s_val.split("\n")
            lines = sum(
                max(1, (len(line) + max(1, col_w - 3)) // max(1, col_w - 2))
                for line in explicit_lines
            )
            max_lines = max(max_lines, lines)
        ws_rel.set_row(idx, min(260, max(36, max_lines * 16 + 10)))
        for col_i, val in enumerate(row_values):
            fmt_to_use = center_fmt if col_i == 0 else row_fmt
            ws_rel.write(idx, col_i, val, fmt_to_use)

    # 1. Parts
    ws_parts = wb.add_worksheet("Parts")
    ws_parts.freeze_panes(1, 0)
    ws_parts.set_row(0, 32)
    p_headers = [
        "Part Number", "Product Name", "Type", "Specifications", "Uses",
        "In Production", "Matching Numbers", "Manufacturer", "Mfg Country",
        "Mfg Website", "Conflicts", "Source URLs",
    ]
    p_widths = [18, 32, 16, 40, 34, 18, 22, 26, 14, 24, 10, 42]
    for col, (h, w) in enumerate(zip(p_headers, p_widths)):
        ws_parts.set_column(col, col, w)
        ws_parts.write(0, col, h, header_fmt)
    for row_idx, r in enumerate(results, start=1):
        ws_parts.set_row(row_idx, 42)
        row_fmt = alt_cell_fmt if row_idx % 2 == 0 else cell_fmt
        for col_i, val in enumerate([
            r.part_number,
            r.details.product_name,
            r.details.part_type,
            r.details.specifications,
            r.details.uses,
            r.details.in_production,
            ", ".join(r.matching_numbers) or "Not found",
            r.manufacturer.name,
            r.manufacturer.country,
            r.manufacturer.website,
            len(r.conflicts),
            ", ".join(r.details.source_urls) or "Not found",
        ]):
            ws_parts.write(row_idx, col_i, val, row_fmt)

    # 2. Suppliers
    ws_sup = wb.add_worksheet("Suppliers")
    ws_sup.freeze_panes(1, 0)
    ws_sup.set_row(0, 30)
    s_headers = ["Part Number", "Supplier", "Country", "Asking Price", "Condition", "Stock", "Date Checked", "Source URL"]
    s_widths = [18, 28, 12, 18, 14, 16, 22, 48]
    for col, (h, w) in enumerate(zip(s_headers, s_widths)):
        ws_sup.set_column(col, col, w)
        ws_sup.write(0, col, h, header_fmt)
    s_row = 1
    for r in results:
        for s in r.suppliers:
            ws_sup.set_row(s_row, 28)
            row_fmt = alt_cell_fmt if s_row % 2 == 0 else cell_fmt
            for col_i, val in enumerate([
                r.part_number, s.supplier_name, s.country, s.asking_price,
                s.condition, s.stock, s.date_checked, s.source_url,
            ]):
                ws_sup.write(s_row, col_i, val, row_fmt)
            s_row += 1

    # 3. Buyers (Blueprint: Part, Company, Country, Buyer Type, Score, Reasons, Contact, Machines Linked, Proof, Source URL)
    ws_buy = wb.add_worksheet("Buyers")
    b_headers = ["Part Number", "Company", "Country", "Buyer Type", "Score", "Reasons", "Contact", "Machines Linked", "Proof", "Source URL"]
    for col, h in enumerate(b_headers):
        ws_buy.write(0, col, h, header_fmt)
    b_row = 1
    for r in results:
        for b in r.buyers:
            contact = next((m.replace("Contact:", "").strip() for m in b.machines_linked if m.startswith("Contact:")), "Not published")
            ws_buy.write_row(b_row, 0, [
                r.part_number, b.company_name, b.country, b.buyer_type.value,
                b.score, "; ".join(b.reasons), contact, ", ".join(b.machines_linked),
                b.proof_snippet, b.source_url,
            ])
            b_row += 1

    # 4. Market View
    ws_mkt = wb.add_worksheet("Market View")
    m_headers = ["Country", "Suppliers", "Total Buyers", "Confirmed", "Probable", "Potential"]
    for col, h in enumerate(m_headers):
        ws_mkt.write(0, col, h, header_fmt)
    for row_idx, m in enumerate(compute_market_view(results), start=1):
        ws_mkt.write_row(row_idx, 0, [
            m["country"], m["suppliers"], m["buyers"], m["confirmed"], m["probable"], m["potential"]
        ])

    # 5. Alternatives
    ws_alt = wb.add_worksheet("Alternatives")
    a_headers = ["Part Number", "Alternative Part", "Manufacturer", "Reason", "Source URL"]
    for col, h in enumerate(a_headers):
        ws_alt.write(0, col, h, header_fmt)
    a_row = 1
    for r in results:
        for a in r.alternatives:
            ws_alt.write_row(a_row, 0, [r.part_number, a.part_number, a.manufacturer, a.reason, a.source_url])
            a_row += 1

    # 6. Conflicts
    ws_conf = wb.add_worksheet("Conflicts")
    c_headers = ["Part Number", "Field", "Value", "Source URL"]
    for col, h in enumerate(c_headers):
        ws_conf.write(0, col, h, header_fmt)
    c_row = 1
    for r in results:
        for c in r.conflicts:
            for cl in c.claims:
                ws_conf.write_row(c_row, 0, [r.part_number, c.field_name, str(cl.value), cl.evidence.source_url])
                c_row += 1

    # Blueprint Sheet: Availability (part, seller, country, region, quantity, price, currency, condition, link, date checked)
    ws_avail = wb.add_worksheet("Availability")
    avail_headers = ["Part", "Seller", "Country", "Region", "Quantity", "Price", "Currency", "Condition", "Link", "Date Checked"]
    ws_avail.write_row(0, 0, avail_headers, header_fmt)
    av_row = 1
    for r in results:
        for sup in r.suppliers:
            raw_p = sup.asking_price or "Not published"
            curr = "USD" if "$" in raw_p else ("EUR" if "€" in raw_p else ("GBP" if "£" in raw_p else ("INR" if "₹" in raw_p else "Not published")))
            ws_avail.write_row(av_row, 0, [
                r.part_number,
                sup.supplier_name,
                sup.country,
                map_country_to_region(sup.country),
                sup.stock,
                raw_p,
                curr,
                sup.condition,
                sup.source_url,
                sup.date_checked,
            ], cell_fmt)
            av_row += 1

    # Blueprint Sheet: Evidence (every cell's source address, quoted line and capture time)
    ws_ev = wb.add_worksheet("Evidence")
    ev_headers = ["Part", "Field", "Value", "Source Address", "Quoted Line", "Capture Time", "Status"]
    ws_ev.write_row(0, 0, ev_headers, header_fmt)
    e_row = 1
    for r in results:
        for f in r.findings:
            ws_ev.write_row(e_row, 0, [
                r.part_number,
                f.field_name,
                str(f.value),
                f.evidence.source_url,
                f.evidence.snippet,
                f.evidence.fetched_at,
                f.status.value,
            ], cell_fmt)
            e_row += 1

    try:
        wb.close()
        return out
    except FileCreateError:
        # Fallback if the user currently has the .xlsx file open in Excel/WPS
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fallback = out.with_name(f"{out.stem}_{stamp}{out.suffix}")
        wb.filename = str(fallback)
        wb.close()
        return fallback


def _p(text: object, style: ParagraphStyle) -> Paragraph:
    safe = xml_escape(str(text if text is not None else "Not found")).replace("\n", "<br/>")
    return Paragraph(safe, style)


def export_pdf(
    results: list[PartResearchResult],
    output_path: str | Path,
    storage: Optional["Storage"] = None,
    show_sensitive: bool = False,
) -> Path:
    """Export an executive REL Group-themed PDF report with all 13 requested fields per part."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    rel_navy = colors.HexColor("#012236")
    rel_blue = colors.HexColor("#00467e")
    rel_cyan = colors.HexColor("#007cba")
    rel_teal = colors.HexColor("#00b894")
    rel_soft = colors.HexColor("#f2f6fa")
    rel_border = colors.HexColor("#d3e0ec")
    rel_rose_bg = colors.HexColor("#fef1f2")
    rel_rose_txt = colors.HexColor("#991b1b")

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "RelTitle", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=colors.white, spaceAfter=4
    )
    subtitle_style = ParagraphStyle(
        "RelSub", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, leading=13, textColor=colors.HexColor("#d6ecfa")
    )
    section_style = ParagraphStyle(
        "RelSec", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=rel_navy, spaceBefore=10, spaceAfter=6
    )
    part_hdr_style = ParagraphStyle(
        "RelPartHdr", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.2, leading=12, textColor=colors.white
    )
    field_style = ParagraphStyle(
        "RelField", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.8, leading=10, textColor=rel_navy
    )
    val_style = ParagraphStyle(
        "RelVal", parent=styles["Normal"], fontName="Helvetica", fontSize=7.8, leading=10, textColor=colors.HexColor("#22303c")
    )
    kpi_num_style = ParagraphStyle(
        "RelKpiNum", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14, leading=17, textColor=rel_blue, alignment=1
    )
    kpi_lbl_style = ParagraphStyle(
        "RelKpiLbl", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=colors.HexColor("#5c7184"), alignment=1
    )
    ov_hdr_style = ParagraphStyle(
        "RelOvHdr", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.white
    )
    ov_cell_style = ParagraphStyle(
        "RelOvCell", parent=styles["Normal"], fontName="Helvetica", fontSize=7.8, leading=10.5, textColor=colors.HexColor("#22303c")
    )
    conflict_style = ParagraphStyle(
        "RelConflict", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=8.2, leading=11, textColor=rel_rose_txt
    )

    generated_str = datetime.now().strftime("%d %b %Y %H:%M")

    def _draw_chrome(canvas, doc_obj) -> None:  # type: ignore[no-untyped-def]
        canvas.saveState()
        w, h = A4
        # Top thin accent line
        canvas.setFillColor(rel_navy)
        canvas.rect(0, h - 18 * mm, w, 18 * mm, fill=1, stroke=0)
        canvas.setFillColor(rel_teal)
        canvas.rect(0, h - 19 * mm, w, 1 * mm, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(16 * mm, h - 11.5 * mm, "REL GROUP  |  GLOBAL INTELLIGENCE REPORT")
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#b8d9ef"))
        canvas.drawRightString(w - 16 * mm, h - 11.5 * mm, f"Verified Source-Backed Output  ·  {generated_str}")
        # Bottom footer
        canvas.setStrokeColor(rel_border)
        canvas.line(16 * mm, 13 * mm, w - 16 * mm, 13 * mm)
        canvas.setFont("Helvetica", 7.8)
        canvas.setFillColor(colors.HexColor("#5c7184"))
        canvas.drawString(16 * mm, 8.5 * mm, "Prepared for REL Group by Nayaruvi Technologies  ·  No guessed data; unverified claims rejected")
        canvas.drawRightString(w - 16 * mm, 8.5 * mm, f"Page {doc_obj.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(out),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=24 * mm,
        bottomMargin=18 * mm,
        title="REL Group – Global Intelligence Report",
        author="Nayaruvi Technologies",
    )

    story = []

    # Cover / Executive Banner
    banner_tbl = RLTable(
        [[
            Paragraph("REL Group – Global Intelligence Report", title_style),
        ], [
            Paragraph(
                f"Prepared by Nayaruvi Technologies  ·  Generated {generated_str}  ·  "
                f"Access Scope: {'Administrator (Cost & Sales included)' if show_sensitive else 'Standard Team View'}",
                subtitle_style,
            )
        ]],
        colWidths=[178 * mm],
    )
    banner_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), rel_blue),
        ("LEFTPADDING", (0, 0), (-1, -1), 14),
        ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (0, 0), 12),
        ("BOTTOMPADDING", (0, 1), (0, 1), 12),
        ("LINEBELOW", (0, 1), (0, 1), 3, rel_teal),
    ]))
    story.append(banner_tbl)
    story.append(Spacer(1, 5 * mm))

    # KPI Summary Strip
    total_sup = sum(len(r.suppliers) for r in results)
    total_buy = sum(len(r.buyers) for r in results)
    total_conf = sum(len(r.conflicts) for r in results)
    kpi_tbl = RLTable(
        [
            [
                Paragraph(str(len(results)), kpi_num_style),
                Paragraph(str(total_sup), kpi_num_style),
                Paragraph(str(total_buy), kpi_num_style),
                Paragraph(str(total_conf), kpi_num_style),
            ],
            [
                Paragraph("PARTS RESEARCHED", kpi_lbl_style),
                Paragraph("SUPPLIERS FOUND", kpi_lbl_style),
                Paragraph("POSSIBLE BUYERS", kpi_lbl_style),
                Paragraph("CONFLICTS FLAGGED", kpi_lbl_style),
            ],
        ],
        colWidths=[44.5 * mm] * 4,
    )
    kpi_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), rel_soft),
        ("BOX", (0, 0), (-1, -1), 0.75, rel_border),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, rel_border),
        ("TOPPADDING", (0, 0), (-1, 0), 8),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 7),
    ]))
    story.append(kpi_tbl)
    story.append(Spacer(1, 5 * mm))

    # Executive Summary Matrix
    summary_rows = build_rel_summary_rows(results, storage=storage, show_sensitive=show_sensitive)
    if len(results) > 1:
        story.append(Paragraph("Executive Summary", section_style))
    ov_data = [[
        Paragraph("S no", ov_hdr_style),
        Paragraph("Part no", ov_hdr_style),
        Paragraph("Manufacturer", ov_hdr_style),
        Paragraph("Market resale value", ov_hdr_style),
        Paragraph("Suppliers", ov_hdr_style),
        Paragraph("Buyers", ov_hdr_style),
    ]]
    for row_vals, r in zip(summary_rows, results):
        ov_data.append([
            _p(row_vals[0], ov_cell_style),
            _p(row_vals[1], ov_cell_style),
            _p(row_vals[8], ov_cell_style),
            _p(row_vals[10], ov_cell_style),
            _p(len(r.suppliers), ov_cell_style),
            _p(len(r.buyers), ov_cell_style),
        ])
    if len(results) > 1:
        ov_tbl = RLTable(ov_data, colWidths=[12 * mm, 36 * mm, 38 * mm, 56 * mm, 18 * mm, 18 * mm], repeatRows=1)
        ov_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), rel_navy),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, rel_soft]),
            ("BOX", (0, 0), (-1, -1), 0.75, rel_border),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, rel_border),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(ov_tbl)
        story.append(Spacer(1, 4 * mm))

    # Separate Found vs Not-Found parts (per Layout Plan: compact Not-Found table keeps PDF short)
    found_pairs = []
    not_found_pairs = []
    for row_vals, r in zip(summary_rows, results):
        has_data = (
            r.details.product_name != "Not found"
            or r.manufacturer.name != "Not found"
            or bool(r.suppliers)
            or bool(r.buyers)
        )
        if has_data or len(results) == 1:
            found_pairs.append((row_vals, r))
        else:
            not_found_pairs.append((row_vals, r))

    if found_pairs:
        story.append(Paragraph(f"Detailed Part Intelligence Cards ({len(found_pairs)} parts with verified data)", section_style))
    for row_vals, r in found_pairs:
        hdr_tbl = RLTable(
            [[Paragraph(f"#{row_vals[0]}  |  {xml_escape(str(row_vals[1]))}  —  {xml_escape(r.details.product_name)}", part_hdr_style)]],
            colWidths=[178 * mm],
        )
        hdr_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), rel_blue),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LINEBELOW", (0, 0), (-1, -1), 2, rel_cyan),
        ]))

        field_rows = []
        for label, val in zip(REL_SUMMARY_HEADERS, row_vals):
            field_rows.append([_p(label, field_style), _p(val, val_style)])

        if r.conflicts:
            conflict_txt = "; ".join(f"{c.field_name}: {c.note}" for c in r.conflicts)
            field_rows.append([
                Paragraph("Source Conflicts", conflict_style),
                _p(conflict_txt, conflict_style),
            ])

        detail_tbl = RLTable(field_rows, colWidths=[62 * mm, 116 * mm])
        tbl_cmds = [
            ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, rel_soft]),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf3f9")),
            ("BOX", (0, 0), (-1, -1), 0.75, rel_border),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, rel_border),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]
        if r.conflicts:
            tbl_cmds.append(("BACKGROUND", (0, -1), (-1, -1), rel_rose_bg))
        detail_tbl.setStyle(TableStyle(tbl_cmds))

        # Keep header + first rows together; allow very long tables to split cleanly across pages
        story.append(KeepTogether([hdr_tbl]))
        story.append(detail_tbl)
        story.append(Spacer(1, 3.5 * mm))

    if not_found_pairs:
        story.append(Paragraph(f"Parts With No Public Web Data Found ({len(not_found_pairs)})", section_style))
        nf_data = [[
            Paragraph("S no", ov_hdr_style),
            Paragraph("Part no", ov_hdr_style),
            Paragraph("Description", ov_hdr_style),
            Paragraph("QTY", ov_hdr_style),
            Paragraph("Status", ov_hdr_style),
        ]]
        for row_vals, _ in not_found_pairs:
            nf_data.append([
                _p(row_vals[0], ov_cell_style),
                _p(row_vals[1], ov_cell_style),
                _p(str(row_vals[2])[:90], ov_cell_style),
                _p(row_vals[3], ov_cell_style),
                _p("Not found", ov_cell_style),
            ])
        nf_tbl = RLTable(nf_data, colWidths=[14 * mm, 38 * mm, 82 * mm, 22 * mm, 22 * mm], repeatRows=1)
        nf_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), rel_navy),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, rel_soft]),
            ("BOX", (0, 0), (-1, -1), 0.75, rel_border),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, rel_border),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ]))
        story.append(nf_tbl)
        story.append(Spacer(1, 4 * mm))

    # Notes Page / Footer Notes
    story.append(Paragraph("Notes, Sources & Status Definitions", section_style))
    notes_tbl = RLTable([
        [_p("Research Date", field_style), _p(generated_str, val_style)],
        [_p("Sources Checked", field_style), _p("Approved public manufacturer, distributor, reseller, and tender pages discovered via Google Search (Serper) and verified against fetched page text.", val_style)],
        [_p("Status: Found", field_style), _p("Product identity, manufacturer, or supplier listings verified against saved source pages.", val_style)],
        [_p("Status: Conflict", field_style), _p("Two or more sources disagree (e.g., lifecycle or spec); both claims are preserved for human review.", val_style)],
        [_p("Status: Not found", field_style), _p("No verified public web record was found; values are never guessed.", val_style)],
    ], colWidths=[45 * mm, 133 * mm])
    notes_tbl.setStyle(TableStyle([
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, rel_soft]),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf3f9")),
        ("BOX", (0, 0), (-1, -1), 0.75, rel_border),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, rel_border),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(notes_tbl)

    doc.build(story, onFirstPage=_draw_chrome, onLaterPages=_draw_chrome)
    return out
