"""Pilot script: Run the 5-step hybrid intelligence pipeline on 5 parts.

Pipeline:
  1. Find pages   -> Brave Search API (`BRAVE_API_KEY`)
  2. Get data     -> eBay Browse API (`EBAY_CLIENT_ID`/`EBAY_CLIENT_SECRET`), then HTTP-first (+ optional Playwright)
  3. Read         -> Gemini (`GEMINI_API_KEY`) OR Grok (`XAI_API_KEY`) with web search turned OFF
  4. Check        -> Deterministic verbatim quote, exact part number, spec check, condition-isolated pricing
  5. Save & show  -> 3-sheet Excel workbook: `Summary` (13 requested cols), `Offers`, `Evidence`

Usage:
  py -3.13 scripts/pilot_5_parts.py --dry-run
  py -3.13 scripts/pilot_5_parts.py --ai gemini --countries US,UK,DE,IN
  py -3.13 scripts/pilot_5_parts.py --ai grok --countries US,UK,DE,IN
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv
import xlsxwriter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from rel_engine.collectors.brave import BraveSearchClient
from rel_engine.collectors.ebay import EbayBrowseClient
from rel_engine.collectors.fetcher import PageFetcher
from rel_engine.extractor import ExtractedField, PageExtraction, extract_from_page
from rel_engine.hybrid_verify import (
    VerifiedEvidenceRow,
    VerifiedOfferRow,
    summarize_prices_by_condition,
    verify_extraction,
)
from rel_engine.models import utc_now_iso

DEFAULT_PILOT_PARTS = [
    {"s_no": 1, "part_no": "P36649-001", "description": "HPE 1.6TB SAS 12G Mixed Use SFF SSD", "qty": "2"},
    {"s_no": 2, "part_no": "SKF-6205-2RS", "description": "Deep groove ball bearing 25x52x15mm", "qty": "10"},
    {"s_no": 3, "part_no": "DELL-0X79H3", "description": "Dell PowerEdge R740 system board", "qty": "1"},
    {"s_no": 4, "part_no": "6ES7214-1AG40-0XB0", "description": "Siemens SIMATIC S7-1200 CPU 1214C", "qty": "3"},
    {"s_no": 5, "part_no": "UNKNOWN-9999", "description": "", "qty": "1"},
]

SUMMARY_HEADERS = [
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
    "Total sales of 6,3,last month region wise (americas,europe,asia)",
]


def _format_price_summary(offers: list[VerifiedOfferRow]) -> str:
    stats = summarize_prices_by_condition(offers)
    if not stats:
        return "Not found"
    parts = []
    for cond_curr, d in stats.items():
        parts.append(f"{cond_curr}: low {d['low']} / med {d['median']} / high {d['high']} (n={d['count']})")
    return " | ".join(parts)


def write_three_sheet_excel(
    out_path: Path,
    summary_rows: list[dict[str, str]],
    offers: list[VerifiedOfferRow],
    evidence: list[VerifiedEvidenceRow],
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(out_path), {"strings_to_urls": False})
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#012236", "font_color": "#FFFFFF", "border": 1})
    cell_fmt = wb.add_format({"border": 1, "text_wrap": True, "valign": "top"})

    # Sheet 1: Summary (exact 13 requested columns)
    ws1 = wb.add_worksheet("Summary")
    ws1.write_row(0, 0, SUMMARY_HEADERS, hdr_fmt)
    for r_idx, row in enumerate(summary_rows, start=1):
        ws1.write_row(r_idx, 0, [row.get(h, "Not found") for h in SUMMARY_HEADERS], cell_fmt)
    for c_idx in range(len(SUMMARY_HEADERS)):
        ws1.set_column(c_idx, c_idx, 24)

    # Sheet 2: Offers (one row per seller per part)
    ws2 = wb.add_worksheet("Offers")
    offer_headers = [
        "Part no", "Seller", "Country", "Price", "Currency", "Tax Note",
        "Condition", "Stock", "URL", "Source Type", "Spec Flags", "Outlier", "Date Checked",
    ]
    ws2.write_row(0, 0, offer_headers, hdr_fmt)
    now = utc_now_iso()
    for r_idx, o in enumerate(offers, start=1):
        ws2.write_row(r_idx, 0, [
            o.part_number, o.seller, o.country, o.price if o.price is not None else "Not published",
            o.currency, o.tax_note, o.condition, o.stock, o.url, o.source_type,
            "; ".join(o.spec_flags) if o.spec_flags else "OK",
            "YES" if o.outlier_flag else "NO", now,
        ], cell_fmt)
    for c_idx in range(len(offer_headers)):
        ws2.set_column(c_idx, c_idx, 20)

    # Sheet 3: Evidence (source & verbatim quote for every value)
    ws3 = wb.add_worksheet("Evidence")
    ev_headers = ["Part no", "Field", "Value", "Exact Quote", "Status", "Rejection Reason", "Source URL", "Snapshot", "Model"]
    ws3.write_row(0, 0, ev_headers, hdr_fmt)
    for r_idx, ev in enumerate(evidence, start=1):
        ws3.write_row(r_idx, 0, [
            ev.part_number, ev.field_name, ev.value, ev.exact_quote, ev.status,
            ev.rejection_reason, ev.source_url, ev.snapshot_file, ev.model_used,
        ], cell_fmt)
    for c_idx in range(len(ev_headers)):
        ws3.set_column(c_idx, c_idx, 24)

    wb.close()
    return out_path


def run_dry_run(out_path: Path) -> None:
    """Offline end-to-end check proving quote verification, suffix matching, and SAS/SATA checks."""
    print("Running --dry-run (no API keys required)...")
    samples = [
        (
            DEFAULT_PILOT_PARTS[0],
            "https://example.com/p36649-001",
            "HPE P36649-001 1.6TB SAS 12G Mixed Use SFF SSD. Seller: ServerSupply (US). Price: USD 695.00 ex tax. Condition: New. Stock: 4 in stock. Manufacturer: Kioxia (HPE option). Used in: ProLiant DL380 Gen10.",
            PageExtraction(
                model_used="dry-run",
                part_number_seen=ExtractedField(value="P36649-001", exact_quote="P36649-001"),
                product_name=ExtractedField(value="1.6TB SAS 12G Mixed Use SFF SSD", exact_quote="1.6TB SAS 12G Mixed Use SFF SSD"),
                manufacturer=ExtractedField(value="Kioxia", exact_quote="Manufacturer: Kioxia"),
                where_used=ExtractedField(value="ProLiant DL380 Gen10", exact_quote="Used in: ProLiant DL380 Gen10"),
                seller=ExtractedField(value="ServerSupply", exact_quote="Seller: ServerSupply"),
                country=ExtractedField(value="US", exact_quote="ServerSupply (US)"),
                price=ExtractedField(value=695.00, exact_quote="Price: USD 695.00"),
                currency=ExtractedField(value="USD", exact_quote="USD 695.00"),
                tax_note=ExtractedField(value="ex tax", exact_quote="ex tax"),
                condition=ExtractedField(value="New", exact_quote="Condition: New"),
                stock=ExtractedField(value="4", exact_quote="Stock: 4 in stock"),
                interface=ExtractedField(value="SAS", exact_quote="1.6TB SAS 12G"),
            ),
        ),
        (
            DEFAULT_PILOT_PARTS[0],
            "https://example.com/bad-sata-listing",
            "HPE P36649-001 1.6TB SATA SSD Refurbished Price: USD 420.00 Seller: CheapParts UK.",
            PageExtraction(
                model_used="dry-run",
                part_number_seen=ExtractedField(value="P36649-001", exact_quote="P36649-001"),
                seller=ExtractedField(value="CheapParts UK", exact_quote="Seller: CheapParts UK"),
                price=ExtractedField(value=420.00, exact_quote="Price: USD 420.00"),
                currency=ExtractedField(value="USD", exact_quote="USD 420.00"),
                condition=ExtractedField(value="Refurbished", exact_quote="Refurbished"),
                interface=ExtractedField(value="SATA", exact_quote="1.6TB SATA SSD"),
            ),
        ),
        (
            DEFAULT_PILOT_PARTS[0],
            "https://example.com/wrong-suffix",
            "HPE P36649-001-02 drive assembly Price: USD 500.00 Seller: VariantCo.",
            PageExtraction(
                model_used="dry-run",
                part_number_seen=ExtractedField(value="P36649-001", exact_quote="P36649-001"),
                seller=ExtractedField(value="VariantCo", exact_quote="Seller: VariantCo"),
                price=ExtractedField(value=500.00, exact_quote="Price: USD 500.00"),
                currency=ExtractedField(value="USD", exact_quote="USD 500.00"),
            ),
        ),
    ]

    all_offers: list[VerifiedOfferRow] = []
    all_evidence: list[VerifiedEvidenceRow] = []
    for part, url, text, ext in samples:
        res = verify_extraction(part["part_no"], part["description"], url, text, "dry-run-snapshot", ext, "http")
        all_evidence.extend(res.evidence)
        if res.offer:
            all_offers.append(res.offer)
        print(f"  [{part['part_no']}] {url} -> match={res.part_match} spec_flags={res.spec_flags}")

    summary_rows = []
    for part in DEFAULT_PILOT_PARTS:
        pn = part["part_no"]
        pn_offers = [o for o in all_offers if o.part_number == pn]
        pn_ev = [e for e in all_evidence if e.part_number == pn and e.status == "verified"]
        by_field = {e.field_name: e.value for e in pn_ev}
        summary_rows.append({
            "S no": str(part["s_no"]),
            "Part no": pn,
            "Description": part["description"] or "Not provided",
            "QTY": part["qty"],
            "Cost": "Admin-only (not searched)",
            "sales": "Admin-only (not searched)",
            "Alternative hp part no or product no": by_field.get("alternative_part_no", "Not found"),
            "Relevant manufacturing part": by_field.get("relevant_mfg_part", "Not found"),
            "Manufacturer": by_field.get("manufacturer", "Not found"),
            "Where the part is used": by_field.get("where_used", "Not found"),
            "Market resale value": _format_price_summary(pn_offers),
            "Largest buyer of this particular part upto 10 with their contact (email or phone)": "Not found",
            "Total sales of 6,3,last month region wise (americas,europe,asia)": "Internal company data only",
        })

    saved = write_three_sheet_excel(out_path, summary_rows, all_offers, all_evidence)
    print(f"Dry-run complete! Excel saved to: {saved}")


def run_live_pilot(ai_provider: str, countries: list[str], use_playwright: bool, max_pages: int, out_path: Path) -> None:
    brave = BraveSearchClient()
    ebay = EbayBrowseClient()
    fetcher = PageFetcher(use_playwright_fallback=use_playwright)

    if not brave.configured and not ebay.configured:
        raise SystemExit("No search API configured. Set BRAVE_API_KEY (and/or EBAY_CLIENT_ID + EBAY_CLIENT_SECRET) in .env, or pass --dry-run.")

    all_offers: list[VerifiedOfferRow] = []
    all_evidence: list[VerifiedEvidenceRow] = []
    summary_rows: list[dict[str, str]] = []

    for part in DEFAULT_PILOT_PARTS:
        pn = part["part_no"]
        desc = part["description"]
        print(f"\n=== [{part['s_no']}/5] {pn} ===")

        part_offers: list[VerifiedOfferRow] = []
        part_evidence: list[VerifiedEvidenceRow] = []

        # Step 2a: Official eBay Browse API first
        if ebay.configured:
            for eo in ebay.search_offers(pn, limit=5):
                part_offers.append(
                    VerifiedOfferRow(
                        part_number=pn,
                        seller=eo.seller,
                        country=eo.country,
                        price=eo.price,
                        currency=eo.currency,
                        tax_note=eo.tax_note,
                        condition=eo.condition,
                        stock=eo.stock,
                        url=eo.url,
                        source_type="ebay_api",
                    )
                )

        # Step 1: Brave Search API
        hits = brave.search_part(pn, countries=countries or None, count_per_query=max_pages) if brave.configured else []
        for hit in hits[:max_pages]:
            snap = fetcher.fetch(hit.url)
            if snap.status != "fetched":
                print(f"  SKIP ({snap.status}): {hit.url} — {snap.error}")
                continue
            try:
                ext = extract_from_page(ai_provider, pn, hit.url, snap.text)
            except Exception as exc:
                print(f"  AI extraction failed for {hit.url}: {exc}")
                continue
            check = verify_extraction(pn, desc, hit.url, snap.text, snap.snapshot_file, ext, snap.fetch_method)
            part_evidence.extend(check.evidence)
            if check.offer:
                part_offers.append(check.offer)
            print(f"  CHECKED: {hit.url} | match={check.part_match} | flags={check.spec_flags}")

        all_offers.extend(part_offers)
        all_evidence.extend(part_evidence)
        verified_map = {e.field_name: e.value for e in part_evidence if e.status == "verified"}
        summary_rows.append({
            "S no": str(part["s_no"]),
            "Part no": pn,
            "Description": desc or "Not provided",
            "QTY": part["qty"],
            "Cost": "Admin-only (not searched)",
            "sales": "Admin-only (not searched)",
            "Alternative hp part no or product no": verified_map.get("alternative_part_no", "Not found"),
            "Relevant manufacturing part": verified_map.get("relevant_mfg_part", "Not found"),
            "Manufacturer": verified_map.get("manufacturer", "Not found"),
            "Where the part is used": verified_map.get("where_used", "Not found"),
            "Market resale value": _format_price_summary(part_offers),
            "Largest buyer of this particular part upto 10 with their contact (email or phone)": "Not found",
            "Total sales of 6,3,last month region wise (americas,europe,asia)": "Internal company data only",
        })

    saved = write_three_sheet_excel(out_path, summary_rows, all_offers, all_evidence)
    print(f"\nPilot complete! 3-sheet Excel report saved to: {saved}")


def main() -> None:
    ap = argparse.ArgumentParser(description="REL Group 5-part hybrid pipeline pilot")
    ap.add_argument("--ai", choices=["gemini", "grok"], default="gemini", help="Single AI extraction provider (search OFF)")
    ap.add_argument("--countries", default="US,UK,DE,IN", help="Comma-separated country codes for Brave search")
    ap.add_argument("--max-pages", type=int, default=4, help="Max pages fetched per part")
    ap.add_argument("--playwright", action="store_true", help="Enable Playwright fallback for JS-heavy pages")
    ap.add_argument("--dry-run", action="store_true", help="Run offline verification demo without API keys")
    ap.add_argument("--out", default=str(ROOT / "reports" / "pilot_5_parts.xlsx"), help="Output Excel path")
    args = ap.parse_args()

    out_path = Path(args.out)
    if args.dry_run:
        run_dry_run(out_path)
    else:
        countries = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
        run_live_pilot(args.ai, countries, args.playwright, args.max_pages, out_path)


if __name__ == "__main__":
    main()
