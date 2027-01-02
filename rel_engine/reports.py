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
from rel_engine.pricing import (
    USD_TO_EUR_RATE as _SHARED_USD_TO_EUR_RATE,
    parse_amount as _shared_parse_amount,
    parse_price_with_currency as _shared_parse_price,
    to_eur as _shared_to_eur,
)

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
        amt, _, matched_raw = _shared_parse_price(raw)
        if amt is not None and amt > 0:
            prices.append((amt, matched_raw or raw, s.supplier_name))
    prices.sort(key=lambda x: x[0])
    return prices


def _format_resale_value(result: PartResearchResult) -> str:
    # M11: Never mix different currencies in a single price range; convert to EUR when comparing multiple
    eur_items: list[tuple[float, str]] = []
    for s in result.suppliers:
        amt, cur, raw = _shared_parse_price(s.asking_price or "")
        eur = _shared_to_eur(amt, cur) if amt and cur else None
        if eur is not None:
            eur_items.append((eur, f"{raw} ({s.supplier_name})"))
    if not eur_items:
        return "Not found"
    eur_items.sort(key=lambda x: x[0])
    if len(eur_items) == 1:
        return f"~€{eur_items[0][0]:,.2f} [{eur_items[0][1]}]"
    return f"~€{eur_items[0][0]:,.2f} - €{eur_items[-1][0]:,.2f} ({len(eur_items)} exact-PN listings)"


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
    """L5: Count public source presence by region using exact hostname TLD (never substring match)."""
    from urllib.parse import urlparse as _urlparse
    americas, europe, asia, unverified = 0, 0, 0, 0
    eu_tlds = (".uk", ".eu", ".de", ".lt", ".nl", ".no", ".be", ".fr", ".ru", ".cz", ".ro", ".es", ".it", ".pl", ".se", ".at", ".ch")
    asia_tlds = (".in", ".ae", ".sg", ".jp", ".cn", ".kr", ".tw", ".my", ".th", ".hk")
    am_tlds = (".us", ".ca", ".mx", ".br")
    for u in result.details.source_urls:
        host = _urlparse(u or "").netloc.lower().split(":")[0]
        tld = "." + host.rsplit(".", 1)[-1] if "." in host else ""
        if tld in eu_tlds:
            europe += 1
        elif tld in asia_tlds:
            asia += 1
        elif tld in am_tlds:
            americas += 1
        else:
            unverified += 1
    return (
        f"Public listings by region — Americas: {americas}, Europe: {europe}, Asia: {asia}, Global/Unverified: {unverified} "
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
        # M12: Never substitute supplier stock for internal inventory QTY
        internal_qty = (sens.extra.get("QTY") or sens.extra.get("qty")) if sens else None
        qty_val = internal_qty if internal_qty not in (None, "") else "Not provided"
        if show_sensitive and sens is not None:
            cost_val = sens.cost or ""
            sales_val = sens.sales or ""
        elif sens is not None and (sens.cost or sens.sales):
            cost_val = "Restricted (Admin only)"
            sales_val = "Restricted (Admin only)"
        else:
            cost_val = ""
            sold_notes = [
                f"{s.condition} @ {s.asking_price} ({s.supplier_name})"
                for s in r.suppliers
                if s.condition and ("sold" in s.condition.lower() or "procured" in s.condition.lower())
            ]
            sales_val = " | ".join(sold_notes) if sold_notes else ""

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
            buyers_str = "Not public; see Potential Buyers tab"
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


from rel_engine.fx import fetch_daily_rates as _fetch_daily_rates

_FX_INFO = _fetch_daily_rates(allow_network=False)
USD_TO_EUR_RATE = _FX_INFO.to_eur_factor("USD") or 0.86
GBP_TO_EUR_RATE = _FX_INFO.to_eur_factor("GBP") or 1.17
INR_TO_EUR_RATE = _FX_INFO.to_eur_factor("INR") or (1.0 / 91.0)

def _parse_numeric(raw_val: object) -> Optional[float]:
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if not s or s.lower() in {"not found", "not confirmed", "none", "nan", "-"}:
        return None
    return _shared_parse_amount(s)


def _price_to_eur(raw_price: str) -> Optional[float]:
    if not raw_price:
        return None
    amt, cur, _ = _shared_parse_price(raw_price)
    return _shared_to_eur(amt, cur)


_RESELLER_SUFFIX_RE = re.compile(
    r"-(?:0\d|FS|BN|AM|AX|IG|CR|RF|REF|PULL|NEW|OS|BULK|RW|OE|OEM|RC|NOB|OB|US|EU)$",
    re.IGNORECASE,
)


def _lowest_resale_with_source(result: PartResearchResult) -> tuple[Optional[float], str]:
    """L6: Return (lowest_eur, source_url) for EXACT-part supplier listings only (keep alternatives separate)."""
    candidates: list[tuple[float, str]] = []
    for s in result.suppliers:
        eur = _price_to_eur(s.asking_price or "")
        if eur is not None and eur > 0:
            candidates.append((eur, s.source_url or ""))
    if not candidates:
        return None, ""
    substantive = [c for c in candidates if c[0] >= 10.0]
    pool = substantive if substantive else candidates
    return min(pool, key=lambda x: x[0])


def _clean_part_token(tok: str, own_pn: str) -> bool:
    t = (tok or "").strip().upper()
    own_up = (own_pn or "").strip().upper()
    if len(t) < 5 or len(t) > 22:
        return False
    if not re.search(r"\d", t):  # reject plain words like ZAHLUNGSM, BROWSER, PRODUCTS
        return False
    if re.fullmatch(r"\d{12,14}", t):  # reject EAN/UPC barcodes
        return False
    if t == own_up:
        return False
    if t.startswith(own_up + "-") or _RESELLER_SUFFIX_RE.search(t):
        return False
    return True


def _split_alt_numbers(result: PartResearchResult) -> tuple[str, str]:
    """Separate verified replacement numbers from other cross-reference part numbers (format-agnostic)."""
    dyn_repls: list[str] = list((result.dynamic_product.replacement_numbers if result.dynamic_product else []) or [])
    repl_out: list[str] = []
    other_out: list[str] = []
    for num in dict.fromkeys(list(result.matching_numbers) + dyn_repls):
        nu = num.strip()
        if not _clean_part_token(nu, result.part_number):
            continue
        if nu in dyn_repls:
            if nu not in repl_out:
                repl_out.append(nu)
        elif nu not in other_out:
            other_out.append(nu)
    return (
        ", ".join(repl_out[:4]) if repl_out else "Not confirmed",
        ", ".join(other_out[:4]) if other_out else "Not confirmed",
    )


def _format_where_used(result: PartResearchResult) -> str:
    """Clean, deduplicated compatibility text — no ad fluff, cut-off fragments, or guesses."""
    deduped: list[str] = []
    seen_keys: set[str] = set()
    for m in result.machines:
        cm = re.sub(r"\s+server$", "", (m or "").strip(), flags=re.IGNORECASE)
        key = re.sub(r"\s+", " ", cm.lower())
        if cm and key != "not found" and key not in seen_keys:
            seen_keys.add(key)
            deduped.append(cm)
    if deduped:
        return ", ".join(deduped[:8])[:180]
    uses = (result.details.uses or "").strip()
    uses_low = uses.lower()
    _bad_phrases = (
        "specifically crafted", "seamless compatibility", "reliable integration",
        "established hardware", "shop ", "cart", "wishlist", "star", "⭐", "buy now",
    )
    if (
        uses
        and uses_low != "not found"
        and not uses[0].islower()
        and not re.match(r"^[A-Z]\s+[A-Z]", uses)
        and not any(bp in uses_low for bp in _bad_phrases)
    ):
        # Trim neatly at a word boundary
        if len(uses) > 120:
            uses = uses[:120].rsplit(" ", 1)[0]
        return uses
    return "Not verified"


def _extract_qty_cost_sales(
    result: PartResearchResult, storage: Optional["Storage"], show_sensitive: bool
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    if not (show_sensitive and storage is not None):
        return None, None, None
    sens = storage.get_sensitive(result.part_number)
    if sens is None:
        return None, None, None
    qty_val: Optional[float] = None
    for k, v in (sens.extra or {}).items():
        if re.search(r"\b(qty|quantity|stock|units|count)\b", str(k), re.IGNORECASE):
            qty_val = _parse_numeric(v)
            if qty_val is not None:
                break
    # M11: Convert currency-tagged Cost/Sales to EUR instead of mislabeling $450 as €450
    def _to_eur_keep_plain(raw_v: Optional[str]) -> Optional[float]:
        if raw_v in (None, ""):
            return None
        amt, cur, _ = _shared_parse_price(str(raw_v))
        if amt is not None and cur is not None:
            return _shared_to_eur(amt, cur)
        return _parse_numeric(raw_v)

    cost_val = _to_eur_keep_plain(sens.cost)
    sales_val = _to_eur_keep_plain(sens.sales)
    return qty_val, cost_val, sales_val


def export_excel(
    results: list[PartResearchResult],
    output_path: str | Path,
    storage: Optional["Storage"] = None,
    show_sensitive: bool = False,
) -> Path:
    """Export Excel report in the exact 2-sheet REL Group format: Parts Report + Potential Buyers."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(out), {"strings_to_urls": False})

    header_fmt = wb.add_format({
        "font_name": "Calibri",
        "bold": True,
        "bg_color": "#173E5F",
        "font_color": "#FFFFFF",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 10,
    })
    sub_header_fmt = wb.add_format({
        "font_name": "Calibri",
        "bold": True,
        "bg_color": "#1E547D",
        "font_color": "#FFFFFF",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 9.5,
    })
    cell_fmt = wb.add_format({
        "font_name": "Calibri",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "left",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 9.5,
    })
    alt_cell_fmt = wb.add_format({
        "font_name": "Calibri",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "left",
        "border": 1,
        "border_color": "#BFBFBF",
        "bg_color": "#F5F8FB",
        "font_size": 9.5,
    })
    center_fmt = wb.add_format({
        "font_name": "Calibri",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 9.5,
    })
    alt_center_fmt = wb.add_format({
        "font_name": "Calibri",
        "text_wrap": True,
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "bg_color": "#F5F8FB",
        "font_size": 9.5,
    })
    num_fmt = wb.add_format({
        "font_name": "Calibri",
        "num_format": "€#,##0.00",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 9.5,
    })
    alt_num_fmt = wb.add_format({
        "font_name": "Calibri",
        "num_format": "€#,##0.00",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "bg_color": "#F5F8FB",
        "font_size": 9.5,
    })
    qty_fmt = wb.add_format({
        "font_name": "Calibri",
        "num_format": "#,##0",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "font_size": 9.5,
    })
    alt_qty_fmt = wb.add_format({
        "font_name": "Calibri",
        "num_format": "#,##0",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#BFBFBF",
        "bg_color": "#F5F8FB",
        "font_size": 9.5,
    })
    yellow_fmt = wb.add_format({
        "font_name": "Calibri",
        "bg_color": "#FFF2CC",
        "num_format": "€#,##0.00",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#D6B656",
        "font_size": 9.5,
    })
    yellow_int_fmt = wb.add_format({
        "font_name": "Calibri",
        "bg_color": "#FFF2CC",
        "num_format": "#,##0",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#D6B656",
        "font_size": 9.5,
    })
    total_fmt = wb.add_format({
        "bold": True,
        "bg_color": "#E2E8F0",
        "valign": "vcenter",
        "border": 1,
        "border_color": "#94A3B8",
        "font_size": 10,
    })
    total_qty_fmt = wb.add_format({
        "bold": True,
        "bg_color": "#E2E8F0",
        "num_format": "#,##0",
        "valign": "vcenter",
        "align": "center",
        "border": 1,
        "border_color": "#94A3B8",
        "font_size": 10,
    })
    note_fmt = wb.add_format({
        "italic": True,
        "font_color": "#475569",
        "font_size": 9,
        "text_wrap": True,
        "valign": "vcenter",
    })
    note_rate_fmt = wb.add_format({
        "bold": True,
        "num_format": "0.00",
        "font_color": "#0B3C5D",
        "font_size": 9.5,
        "align": "center",
    })
    url_fmt = wb.add_format({
        "font_color": "#0B5394",
        "underline": True,
        "font_size": 9,
        "valign": "vcenter",
        "border": 1,
        "border_color": "#CBD5E1",
        "text_wrap": True,
    })

    # ── Sheet 1: Parts (Exact 21-column two-row merged layout matching reference sheet) ──
    ws = wb.add_worksheet("Parts")
    ws.freeze_panes(2, 3)
    ws.set_landscape()
    ws.fit_to_pages(1, 0)
    ws.set_row(0, 32)
    ws.set_row(1, 22)

    col_widths = [
        6,   # A: S no
        15,  # B: Part no
        38,  # C: Description
        7,   # D: QTY
        10,  # E: Cost (€)
        12,  # F: Sales price (€)
        24,  # G: Alternative HP part no or product no
        24,  # H: Relevant manufacturing part
        22,  # I: Manufacturer
        30,  # J: Where the part is used
        18,  # K: Market resale value (€, lowest listing)
        28,  # L: Largest buyers (up to 10) with contact
        10, 10, 10,  # M-O: Last 6 months
        10, 10, 10,  # P-R: Last 3 months
        10, 10, 10,  # S-U: Last month
    ]
    for col, w in enumerate(col_widths):
        ws.set_column(col, col, w)

    single_headers = [
        "S no",
        "Part no",
        "Description",
        "QTY",
        "Cost (€)",
        "Sales price (€)",
        "Alternative HP part no or product no",
        "Relevant manufacturing part",
        "Manufacturer",
        "Where the part is used",
        "Market resale value (€, lowest listing)",
        "Largest buyers (up to 10) with contact",
    ]
    for col, h in enumerate(single_headers):
        ws.merge_range(0, col, 1, col, h, header_fmt)

    ws.merge_range(0, 12, 0, 14, "Total sales (units): Last 6 months", header_fmt)
    ws.merge_range(0, 15, 0, 17, "Total sales (units): Last 3 months", header_fmt)
    ws.merge_range(0, 18, 0, 20, "Total sales (units): Last month", header_fmt)
    for start_col in (12, 15, 18):
        ws.write(1, start_col, "Americas", sub_header_fmt)
        ws.write(1, start_col + 1, "Europe", sub_header_fmt)
        ws.write(1, start_col + 2, "Asia", sub_header_fmt)
    ws.set_column(21, 21, 18)
    ws.set_column(22, 22, 40)
    ws.merge_range(0, 21, 1, 21, "Verification Status", header_fmt)
    ws.merge_range(0, 22, 1, 22, "Notes / Resale Source", header_fmt)

    data_start_row = 2
    for i, r in enumerate(results):
        row = data_start_row + i
        is_alt = (i % 2 == 1)
        tf = alt_cell_fmt if is_alt else cell_fmt
        cf = alt_center_fmt if is_alt else center_fmt
        nf = alt_num_fmt if is_alt else num_fmt
        qf = alt_qty_fmt if is_alt else qty_fmt

        qty_val, cost_val, sales_val = _extract_qty_cost_sales(r, storage, show_sensitive)
        hp_alt, mfg_part = _split_alt_numbers(r)
        mfg_name = r.manufacturer.name if r.manufacturer.name and r.manufacturer.name != "Not found" else "Not confirmed"
        where_used = _format_where_used(r)
        resale_eur, resale_url = _lowest_resale_with_source(r)

        if r.buyers:
            buyer_lines = []
            for b in r.buyers[:10]:
                contact = next(
                    (m.replace("Contact:", "").strip() for m in b.machines_linked if m.startswith("Contact:")),
                    "contact on site",
                )
                buyer_lines.append(f"{b.company_name} ({b.country}) - {contact}")
            buyers_cell = "; ".join(buyer_lines)
        else:
            buyers_cell = "Not public; see Potential Buyers tab"

        desc_text = r.original_description or r.details.product_name or "Not found"
        max_lines = max(
            1,
            (len(r.part_number) // 13) + 1,
            (len(desc_text) // 34) + 1,
            (len(hp_alt) // 22) + 1,
            (len(mfg_part) // 22) + 1,
            (len(where_used) // 28) + 1,
        )
        ws.set_row(row, max(28, min(72, max_lines * 15 + 6)))
        ws.write_number(row, 0, i + 1, cf)
        ws.write_string(row, 1, r.part_number, cf)
        ws.write_string(row, 2, desc_text, tf)

        if qty_val is not None:
            ws.write_number(row, 3, qty_val, qf)
        else:
            ws.write_blank(row, 3, None, qf)

        if cost_val is not None:
            ws.write_number(row, 4, cost_val, nf)
        else:
            ws.write_blank(row, 4, None, nf)

        # Yellow editable Sales price (€)
        if sales_val is not None:
            ws.write_number(row, 5, sales_val, yellow_fmt)
        else:
            ws.write_blank(row, 5, None, yellow_fmt)

        ws.write_string(row, 6, hp_alt, cf)
        ws.write_string(row, 7, mfg_part, cf)
        ws.write_string(row, 8, mfg_name, cf)
        ws.write_string(row, 9, where_used, tf)

        if resale_eur is not None:
            if resale_url and resale_url.startswith(("http://", "https://")):
                ws.write_url(row, 10, resale_url, nf, string=f"€{resale_eur:,.2f}")
            else:
                ws.write_number(row, 10, resale_eur, nf)
        else:
            ws.write_string(row, 10, "Not verified", cf)

        ws.write_string(row, 11, buyers_cell, cf)

        # Yellow editable regional sales cells (M..U)
        for col in range(12, 21):
            ws.write_blank(row, col, None, yellow_int_fmt)

        # Verification status & conflict/source note (cols V-W)
        has_oem = any(
            getattr(getattr(f, "evidence", None), "authority_tier", None)
            and f.evidence.authority_tier.value == "official_oem"
            for f in r.findings
        )
        if r.conflicts:
            status_lbl = "CHECK CONFLICT"
        elif has_oem:
            status_lbl = "OEM Verified"
        elif r.suppliers or r.alternatives:
            status_lbl = "Reseller Listed"
        else:
            status_lbl = "Not Verified"
        note_bits = []
        if r.conflicts:
            note_bits.append(r.conflicts[0].note[:110])
        if resale_url:
            note_bits.append(resale_url)
        note_text = " | ".join(note_bits) if note_bits else "No verified listing link found"
        ws.write_string(row, 21, status_lbl, cf)
        if resale_url and resale_url.startswith(("http://", "https://")) and not r.conflicts:
            ws.write_url(row, 22, resale_url, url_fmt, string=resale_url)
        else:
            ws.write_string(row, 22, note_text, tf)

    last_data_row = data_start_row + len(results) - 1
    total_row = data_start_row + len(results)
    ws.set_row(total_row, 24)
    for col in range(21):
        ws.write_blank(total_row, col, None, total_fmt)
    ws.write_string(total_row, 1, "TOTAL", total_fmt)
    if results:
        ws.write_formula(total_row, 3, f"=SUM(D3:D{last_data_row + 1})", total_qty_fmt)
    else:
        ws.write_number(total_row, 3, 0, total_qty_fmt)

    # L4 + Live FX: Honest dynamic notes showing exact FX rate date and source
    fx_now = _fetch_daily_rates(allow_network=False)
    live_usd_eur = fx_now.to_eur_factor("USD") or USD_TO_EUR_RATE
    note_row = total_row + 2
    ws.write_string(note_row, 1, "Yellow cells are for your own figures (selling price and regional unit sales — not public data).", note_fmt)
    ws.write_string(note_row + 1, 1, f"USD to EUR rate ({fx_now.rate_date}, {fx_now.source}):", note_fmt)
    ws.write_number(note_row + 1, 2, live_usd_eur, note_rate_fmt)
    ws.merge_range(
        note_row + 2, 1, note_row + 2, 10,
        "Market resale value is the lowest verified exact-PN seller asking price converted to EUR (see Price Listings tab for source links, condition, and alternative-product listings). Asking prices are not guaranteed buyer offers.",
        note_fmt,
    )
    ws.merge_range(
        note_row + 3, 1, note_row + 3, 10,
        "'Not confirmed' / 'Not verified' means verified public sources did not establish the value. Cost and QTY come solely from your uploaded file.",
        note_fmt,
    )

    # ── Sheet 2: Price Listings (every linked asking price across all websites) ──
    ws_pl = wb.add_worksheet("Price Listings")
    ws_pl.freeze_panes(1, 0)
    ws_pl.set_row(0, 26)
    pl_headers = ["Part no", "Seller", "Type", "Asking Price", "EUR Equivalent", "Condition", "Stock", "Date Checked", "Source URL"]
    pl_widths = [16, 28, 14, 15, 15, 22, 16, 20, 56]
    for col, (h, w) in enumerate(zip(pl_headers, pl_widths)):
        ws_pl.set_column(col, col, w)
        ws_pl.write_string(0, col, h, header_fmt)
    pl_row = 1
    for r in results:
        rows_for_part: list[tuple[float, str, str, str, str, str, str, str]] = []
        for s in r.suppliers:
            eur = _price_to_eur(s.asking_price or "")
            if eur is not None and eur > 0:
                rows_for_part.append((eur, s.supplier_name, "Exact PN", s.asking_price or "", s.condition or "Not published", s.stock or "Not published", s.date_checked or "", s.source_url or ""))
        for a in r.alternatives:
            eur = _price_to_eur(a.reason or "")
            if eur is not None and eur > 0:
                rows_for_part.append((eur, f"{a.manufacturer} | {a.part_number[:35]}", "Alternative", a.reason[:40], "See listing", "See listing", "", a.source_url or ""))
        rows_for_part.sort(key=lambda x: x[0])
        for eur, seller, ltype, raw_p, cond, stock, dt, surl in rows_for_part:
            tf_p = alt_cell_fmt if pl_row % 2 == 0 else cell_fmt
            cf_p = alt_center_fmt if pl_row % 2 == 0 else center_fmt
            nf_p = alt_num_fmt if pl_row % 2 == 0 else num_fmt
            ws_pl.set_row(pl_row, 24)
            ws_pl.write_string(pl_row, 0, r.part_number, cf_p)
            ws_pl.write_string(pl_row, 1, seller, tf_p)
            ws_pl.write_string(pl_row, 2, ltype, cf_p)
            ws_pl.write_string(pl_row, 3, raw_p, cf_p)
            ws_pl.write_number(pl_row, 4, eur, nf_p)
            ws_pl.write_string(pl_row, 5, cond, cf_p)
            ws_pl.write_string(pl_row, 6, stock, cf_p)
            ws_pl.write_string(pl_row, 7, dt, cf_p)
            if surl.startswith(("http://", "https://")):
                ws_pl.write_url(pl_row, 8, surl, url_fmt, string=surl)
            else:
                ws_pl.write_string(pl_row, 8, surl or "-", tf_p)
            pl_row += 1

    # ── Sheet 3: Conflicts & Checks (physical mismatches, disagreements & rejected claims) ──
    ws_cf = wb.add_worksheet("Conflicts & Checks")
    ws_cf.freeze_panes(1, 0)
    ws_cf.set_row(0, 26)
    cf_headers = ["Part no", "Check / Field", "Issue / Conflict", "Action Needed", "Source URLs"]
    cf_widths = [16, 26, 48, 30, 56]
    for col, (h, w) in enumerate(zip(cf_headers, cf_widths)):
        ws_cf.set_column(col, col, w)
        ws_cf.write_string(0, col, h, header_fmt)
    cf_row = 1
    for r in results:
        for c in r.conflicts:
            tf_c = alt_cell_fmt if cf_row % 2 == 0 else cell_fmt
            urls_c = ", ".join(dict.fromkeys(cl.evidence.source_url for cl in c.claims if cl.evidence.source_url))
            ws_cf.set_row(cf_row, 32)
            ws_cf.write_string(cf_row, 0, r.part_number, center_fmt)
            ws_cf.write_string(cf_row, 1, c.field_name, tf_c)
            ws_cf.write_string(cf_row, 2, c.note, tf_c)
            ws_cf.write_string(cf_row, 3, "Check physical label / OEM datasheet", tf_c)
            ws_cf.write_string(cf_row, 4, urls_c, tf_c)
            cf_row += 1
        if r.rejected_claims:
            tf_c = alt_cell_fmt if cf_row % 2 == 0 else cell_fmt
            ws_cf.set_row(cf_row, 24)
            ws_cf.write_string(cf_row, 0, r.part_number, center_fmt)
            ws_cf.write_string(cf_row, 1, "rejected_unverified_claims", tf_c)
            ws_cf.write_string(cf_row, 2, f"{len(r.rejected_claims)} claim(s) rejected by strict proof gate (missing quote / suffix mismatch / wrong value).", tf_c)
            ws_cf.write_string(cf_row, 3, "Excluded from report automatically", tf_c)
            ws_cf.write_string(cf_row, 4, "-", tf_c)
            cf_row += 1

    # ── Sheet 4: Potential Buyers (Exact 7-column layout) ──
    ws_pb = wb.add_worksheet("Potential Buyers")
    ws_pb.freeze_panes(1, 0)
    ws_pb.set_row(0, 26)
    pb_headers = ["S no", "Company", "Region", "Phone", "Email", "What their site says", "Source page"]
    pb_widths = [6, 26, 26, 22, 34, 38, 56]
    for col, (h, w) in enumerate(zip(pb_headers, pb_widths)):
        ws_pb.set_column(col, col, w)
        ws_pb.write_string(0, col, h, header_fmt)

    buyer_rows: list[tuple[str, str, str, str, str, str]] = []
    seen_companies: set[str] = set()

    # Discovered buyers from research first
    for r in results:
        for b in r.buyers:
            cname = (b.company_name or "").strip()
            key = cname.lower()
            if not cname or key in seen_companies:
                continue
            seen_companies.add(key)
            contact = next(
                (m.replace("Contact:", "").strip() for m in b.machines_linked if m.startswith("Contact:")),
                "-",
            )
            email = contact if "@" in contact else "-"
            phone = contact if ("@" not in contact and any(ch.isdigit() for ch in contact)) else "-"
            region = map_country_to_region(b.country) + (f" ({b.country})" if b.country and b.country != "Not found" else "")
            buyer_rows.append((
                cname,
                region,
                phone,
                email,
                "; ".join(b.reasons)[:120] or f"Matched buyer for {r.part_number}",
                b.source_url or "",
            ))

    # L3: Zero hardcoded product-specific buyback lists — show ONLY dynamically discovered buyers from verified sources

    for idx, (comp, region, phone, email, desc, src_url) in enumerate(buyer_rows, start=1):
        row = idx
        tf = alt_cell_fmt if idx % 2 == 0 else cell_fmt
        cf = alt_center_fmt if idx % 2 == 0 else center_fmt
        ws_pb.set_row(row, 24)
        ws_pb.write_number(row, 0, idx, cf)
        ws_pb.write_string(row, 1, comp, tf)
        ws_pb.write_string(row, 2, region, tf)
        ws_pb.write_string(row, 3, phone, tf)
        ws_pb.write_string(row, 4, email, tf)
        ws_pb.write_string(row, 5, desc, tf)
        if src_url and src_url.startswith(("http://", "https://")):
            ws_pb.write_url(row, 6, src_url, url_fmt, string=src_url)
        else:
            ws_pb.write_string(row, 6, src_url or "-", tf)

    if not buyer_rows:
        ws_pb.merge_range(
            1, 0, 1, 6,
            "No verified public buyers with exact part-number purchase proof were found for these items. Public resellers are listed in the 'Price Listings' tab.",
            note_fmt,
        )
    disc_row = max(len(buyer_rows), 1) + 2
    ws_pb.merge_range(
        disc_row, 1, disc_row, 6,
        "Only buyers discovered dynamically from verified public sources are shown. Buyer names and 6/3/1-month regional sales are typically private — shown as 'Not available' unless loaded from your own sales records.",
        note_fmt,
    )

    # ── Optional Sheet 5: Dynamic Facts (open name/value/unit specs for ANY product type) ──
    all_dyn_facts = [
        (r.part_number, r.dynamic_product.category, r.dynamic_product.brand or "Unknown", f)
        for r in results
        if r.dynamic_product and r.dynamic_product.facts
        for f in r.dynamic_product.facts
    ]
    if all_dyn_facts:
        ws_df = wb.add_worksheet("Dynamic Facts")
        ws_df.freeze_panes(1, 0)
        ws_df.set_row(0, 26)
        df_headers = ["Part no", "Category", "Brand", "Spec Name", "Value", "Unit", "Exact Quote", "Source URL"]
        df_widths = [18, 22, 18, 24, 24, 10, 48, 52]
        for col, (h, w) in enumerate(zip(df_headers, df_widths)):
            ws_df.set_column(col, col, w)
            ws_df.write_string(0, col, h, header_fmt)
        for idx, (pn_v, cat_v, br_v, fact) in enumerate(all_dyn_facts, start=1):
            tf = alt_cell_fmt if idx % 2 == 0 else cell_fmt
            ws_df.set_row(idx, 24)
            ws_df.write_string(idx, 0, pn_v, tf)
            ws_df.write_string(idx, 1, cat_v, tf)
            ws_df.write_string(idx, 2, br_v, tf)
            ws_df.write_string(idx, 3, fact.name, tf)
            ws_df.write_string(idx, 4, fact.value, tf)
            ws_df.write_string(idx, 5, fact.unit, tf)
            ws_df.write_string(idx, 6, fact.quote[:240], tf)
            if fact.source_url and fact.source_url.startswith(("http://", "https://")):
                ws_df.write_url(idx, 7, fact.source_url, url_fmt, string=fact.source_url)
            else:
                ws_df.write_string(idx, 7, fact.source_url or "-", tf)

    try:
        wb.close()
        return out
    except FileCreateError:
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

        if r.dynamic_product and r.dynamic_product.facts:
            fact_lines = [
                f"{f.name}: {f.value}{(' ' + f.unit) if f.unit else ''}"
                for f in r.dynamic_product.facts[:12]
            ]
            field_rows.append([
                _p(f"Verified Specs ({r.dynamic_product.category})", field_style),
                _p("; ".join(fact_lines), val_style),
            ])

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
        [_p("Sources Checked", field_style), _p("Dynamic public web sources checked at runtime (SearXNG / Serper / HTTPX / Firecrawl when online, or clearly labeled Demo fixtures). Always confirm prices and contacts directly before quoting.", val_style)],
        [_p("Status: Found", field_style), _p("Product identity, manufacturer, or supplier listings verified against saved source pages.", val_style)],
        [_p("Status: Conflict", field_style), _p("Two or more sources disagree (e.g., lifecycle or spec); both claims are preserved for human review.", val_style)],
        [_p("Status: Not found", field_style), _p("No verified public web record was found; values are never guessed.", val_style)],
        [_p("FX Rate Date", field_style), _p(f"{_fetch_daily_rates(allow_network=False).rate_date} ({_fetch_daily_rates(allow_network=False).source})", val_style)],
        [_p("Known Limits", field_style), _p("No system can read the whole internet, and some sites block automated reading. Buyer names and 6/3/1-month regional sales are typically private and shown as 'Not available' unless provided from internal company records.", val_style)],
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
