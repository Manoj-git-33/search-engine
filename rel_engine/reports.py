"""CLI dashboard rendering and Excel/PDF report exports."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import matplotlib
matplotlib.use("Agg")
from matplotlib.backends.backend_pdf import PdfPages
import matplotlib.pyplot as plt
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

        row_fmt = alt_cell_fmt if idx % 2 == 0 else cell_fmt
        row_values = [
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
        ]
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

    # 3. Buyers
    ws_buy = wb.add_worksheet("Buyers")
    b_headers = ["Part Number", "Company", "Country", "Buyer Type", "Score", "Reasons", "Machines Linked", "Proof", "Source URL"]
    for col, h in enumerate(b_headers):
        ws_buy.write(0, col, h, header_fmt)
    b_row = 1
    for r in results:
        for b in r.buyers:
            ws_buy.write_row(b_row, 0, [
                r.part_number, b.company_name, b.country, b.buyer_type.value,
                b.score, "; ".join(b.reasons), ", ".join(b.machines_linked),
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


def export_pdf(results: list[PartResearchResult], output_path: str | Path) -> Path:
    """Export a clean multi-page PDF intelligence report."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    with PdfPages(str(out)) as pdf:
        fig, ax = plt.subplots(figsize=(8.5, 11))
        ax.axis("off")
        lines = [
            "REL Group - Global Intelligence Report",
            "Prepared by Nayaruvi Technologies | Verified Source-Backed Output",
            "=" * 78,
            f"Total Parts Researched: {len(results)}",
            f"Total Suppliers Found: {sum(len(r.suppliers) for r in results)}",
            f"Total Possible Buyers: {sum(len(r.buyers) for r in results)}",
            "",
        ]
        for r in results:
            lines.append(f"PART: {r.part_number} — {r.details.product_name}")
            lines.append(f"  Manufacturer: {r.manufacturer.name} ({r.manufacturer.country})")
            lines.append(f"  In Production: {r.details.in_production}")
            lines.append(f"  Suppliers ({len(r.suppliers)}):")
            for s in r.suppliers[:3]:
                lines.append(f"    - {s.supplier_name} [{s.country}] | {s.asking_price} | {s.stock}")
            lines.append(f"  Possible Buyers ({len(r.buyers)}):")
            for b in r.buyers[:3]:
                lines.append(f"    - {b.company_name} [{b.country}] | {b.buyer_type.value} | Score: {b.score}")
            if r.conflicts:
                lines.append(f"  Conflicts: {len(r.conflicts)} source disagreement(s) flagged")
            lines.append("")

        # Paginate at ~48 lines per page
        page_size = 48
        for start in range(0, max(1, len(lines)), page_size):
            fig, ax = plt.subplots(figsize=(8.5, 11))
            ax.axis("off")
            chunk = "\n".join(lines[start : start + page_size])
            ax.text(0.04, 0.96, chunk, va="top", ha="left", fontsize=8.5, family="monospace")
            pdf.savefig(fig, bbox_inches="tight")
            plt.close(fig)

    return out
