"""Regression tests for the code-accuracy audit fixes."""

from __future__ import annotations

import csv
from pathlib import Path
from unittest.mock import MagicMock, patch

from rel_engine.electromind_bridge import _ask_qwen_json, _parse_usd
from rel_engine.ingest import ingest_file
from rel_engine.models import (
    PartResearchResult,
    RawFactClaim,
    SourceEvidence,
    SupplierListing,
)
from rel_engine.pricing import (
    detect_pack_size,
    extract_jsonld_product,
    parse_amount,
    parse_price_with_currency,
)
from rel_engine.reports import _parse_supplier_prices, build_rel_summary_rows
from rel_engine.research import LiveResearchProvider
from rel_engine.verifier import verify_claims


def test_parse_amount_us_eu_in_formats():
    assert parse_amount("€4.560,30") == 4560.30
    assert parse_amount("4.560,30 €") == 4560.30
    assert parse_amount("$1,450.00") == 1450.00
    assert parse_amount("₹1,46,200.00") == 146200.00
    assert parse_amount("€1.450") == 1450.0

    amt, cur, raw = parse_price_with_currency("Price: 4.560,30 € incl. VAT")
    assert (amt, cur) == (4560.30, "EUR")
    assert "4.560,30" in (raw or "")

    assert _parse_usd("₹1,46,200.00") is not None and _parse_usd("₹1,46,200.00") > 1000


def test_cable_price_before_drive_picks_drive_price():
    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    text = (
        "Accessory: SAS power cable $12.99. "
        "Product: HPE P36649-001 1.92TB LFF SAS SSD Price: $1,450.00 In stock."
    )
    claims = prov._extract_deterministic(
        "P36649-001", "https://example.com/p", "HPE P36649-001 1.92TB SAS SSD", text,
        description="SPS-DRV SSD 1.92TB LFF SAS RI LPC DS",
    )
    sups = [c for c in claims if c.category == "supplier"]
    assert len(sups) == 1
    assert sups[0].value["asking_price"] == "$1,450.00"


def test_pack_of_10_computes_unit_price():
    assert detect_pack_size("10-pack enterprise SSD") == 10
    assert detect_pack_size("pack of 10 drives") == 10
    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    text = "HPE P36649-001 1.92TB SAS SSD 10-pack $9,075.95 In stock."
    claims = prov._extract_deterministic(
        "P36649-001", "https://example.com/lot", "HPE P36649-001 10-pack", text,
        description="1.92TB SAS SSD",
    )
    sups = [c for c in claims if c.category == "supplier"]
    assert len(sups) == 1
    assert sups[0].value["asking_price"] == "$907.60"
    assert "Pack of 10" in sups[0].value["condition"]


def test_suffix_variant_rejected_and_review_number_ignored():
    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    # Suffix variant P36649-001-02 must NOT be accepted as an exact match/supplier/part_detail
    claims_var = prov._extract_deterministic(
        "P36649-001", "https://example.com/v", "HPE P36649-001-02",
        "HPE P36649-001-02 drive assembly 1.92TB SAS SSD $999.00",
        description="1.92TB SAS SSD",
    )
    assert all(c.category == "alternative" for c in claims_var)

    # Customer review mentioning 782995-001 must NOT become matching_number
    text = (
        "HPE P36649-001 1.92TB SAS SSD Price $1,200.00. "
        "Customer reviews: Great drive, I also tried 782995-001 last year."
    )
    claims_rev = prov._extract_deterministic(
        "P36649-001", "https://example.com/r", "HPE P36649-001 1.92TB SAS SSD", text,
        description="1.92TB SAS SSD",
    )
    matching = [c for c in claims_rev if c.category == "matching_number"]
    assert matching == []


def test_total_row_skipped_in_ingest(tmp_path: Path):
    csv_path = tmp_path / "parts.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Part no", "Description", "QTY"])
        w.writerow(["P36649-001", "SSD 1.92TB SAS", "2"])
        w.writerow(["TOTAL", "", "2"])
        w.writerow(["Grand Total", "", "2"])
    res = ingest_file(csv_path)
    pns = [p.part_number for p in res.valid_parts]
    assert pns == ["P36649-001"]


def test_verifier_requires_value_in_snippet_and_exact_pn():
    page = "HPE P36649-001-02 drive. Price $999.00."
    url = "https://example.com/x"
    ev = SourceEvidence(source_url=url, snippet="Price $999.00.")
    claim = RawFactClaim(category="supplier", field_name="supplier", value={"asking_price": "$999.00"}, evidence=ev)
    verified, rejected, _ = verify_claims("P36649-001", "SSD", [claim], {url: page})
    assert verified == []
    assert len(rejected) == 1

    # Matching number missing from snippet must be rejected
    page2 = "HPE P36649-001 drive. See specs below."
    ev2 = SourceEvidence(source_url=url, snippet="See specs below.")
    claim2 = RawFactClaim(category="matching_number", field_name="matching_number", value="P36468-B21", evidence=ev2)
    v2, r2, _ = verify_claims("P36649-001", "SSD", [claim2], {url: page2})
    assert v2 == [] and len(r2) == 1


def test_honest_report_columns_and_eu_price_sort():
    res = PartResearchResult(
        part_number="P36649-001",
        original_description="SPS-DRV SSD 1.92TB",
        suppliers=[
            SupplierListing(supplier_name="ShopA", asking_price="€4.560,30", source_url="https://a.example"),
            SupplierListing(supplier_name="ShopB", asking_price="$1,450.00", source_url="https://b.example"),
        ],
    )
    parsed = _parse_supplier_prices(res)
    assert parsed[0][0] == 1450.0
    assert parsed[1][0] == 4560.30

    rows = build_rel_summary_rows([res], storage=None, show_sensitive=True)
    row = rows[0]
    assert row[4] == ""  # Cost must NOT be filled with lowest public price
    assert row[5] == ""  # Sales must NOT be filled with highest public price
    assert "ShopA" not in str(row[11])  # Sellers must NOT be listed as buyers


def test_jsonld_product_extraction():
    html = '''
    <html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"HPE P36649-001","mpn":"P36649-001",
     "brand":{"@type":"Brand","name":"HPE"},
     "offers":{"@type":"Offer","price":"1450.00","priceCurrency":"USD",
               "availability":"https://schema.org/InStock","itemCondition":"https://schema.org/RefurbishedCondition"}}
    </script></head><body></body></html>
    '''
    prod = extract_jsonld_product(html)
    assert prod is not None
    assert prod["mpn"] == "P36649-001"
    assert prod["price"] == 1450.0
    assert prod["currency"] == "USD"
    assert prod["availability"] == "InStock"
    assert prod["condition"] == "RefurbishedCondition"


def test_qwen_options_deterministic_and_120s_timeout():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"response": '{"ok": true}'}
    with patch("rel_engine.electromind_bridge.httpx.post", return_value=mock_resp) as mp:
        out = _ask_qwen_json("test")
    assert out == {"ok": True}
    kwargs = mp.call_args.kwargs
    assert kwargs["timeout"] == 120.0
    assert kwargs["json"]["think"] is False
    assert kwargs["json"]["options"]["temperature"] == 0
    assert kwargs["json"]["options"]["num_ctx"] == 8192


def test_reseller_suffixes_and_cross_category_rejected():
    from rel_engine.models import Product
    from rel_engine.reports import _split_alt_numbers
    r = PartResearchResult(
        part_number="P20798-001",
        original_description="SPS-DRV SSD 1.92TB NVMe U.3 SFF RI SC",
        matching_numbers=["P20798-001-02", "P20798-001-FS", "PRODUCTS", "BROWSER", "0735858421232", "P20131-B21"],
        dynamic_product=Product(part_number="P20798-001", replacement_numbers=["P20131-B21"]),
    )
    hp_alt, mfg = _split_alt_numbers(r)
    assert hp_alt == "P20131-B21"
    assert mfg == "Not confirmed"

    r2 = PartResearchResult(
        part_number="DEL-MMRR9",
        original_description="DIMM 32G 2133MHZ",
        matching_numbers=["MMRR9-BN", "SNPMMRR9C/32G"],
    )
    _, mfg2 = _split_alt_numbers(r2)
    assert "MMRR9-BN" not in mfg2
    assert "SNPMMRR9C/32G" in mfg2

    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    text = "HPE P20798-001 1.92TB NVMe SSD. Replaces: 782995-001 HPE 6TB SAS HDD 7200rpm. Option part number: P20131-B21."
    claims = prov._extract_deterministic(
        "P20798-001", "https://support.hpe.com/doc", "HPE P20798-001 1.92TB NVMe SSD", text,
        description="SPS-DRV SSD 1.92TB NVMe U.3 SFF RI SC",
    )
    mns = [c.value for c in claims if c.category == "matching_number"]
    assert "782995-001" not in mns
    assert "P20131-B21" in mns


def test_where_used_cleans_ads_cutoffs_and_duplicates():
    from rel_engine.models import PartDetails
    from rel_engine.reports import _format_where_used
    r_ad = PartResearchResult(
        part_number="P49752-001",
        original_description="HPE NVMe SSD",
        details=PartDetails(uses="Specifically crafted for seamless compatibility with HPE systems, this SSD ensures reliable integration"),
    )
    assert _format_where_used(r_ad) == "Not verified"

    r_cut = PartResearchResult(
        part_number="817087-001",
        original_description="SPS-DR SSD 1.92TB 2.5 SATA",
        details=PartDetails(uses="ss protection (PLP) - For use with Gen8 servers"),
    )
    assert _format_where_used(r_cut) == "Not verified"

    r_dup = PartResearchResult(
        part_number="817087-001",
        original_description="SPS-DR SSD 1.92TB 2.5 SATA",
        machines=["HPE ProLiant DL180 Gen9", "HPE ProLiant DL180 Gen9 Server"],
    )
    assert _format_where_used(r_dup) == "HPE ProLiant DL180 Gen9"


def test_form_factor_conflict_detected():
    url = "https://example.com/817087"
    page = "HPE 817087-001 1.92TB 3.5-inch LFF SATA SSD $284.16"
    ev = SourceEvidence(source_url=url, snippet=page)
    claim = RawFactClaim(category="supplier", field_name="supplier", value={"asking_price": "$284.16"}, evidence=ev)
    _, _, conflicts = verify_claims("817087-001", "SPS-DR SSD 1.92TB 6G 2.5 SATA RI PLP SCC", [claim], {url: page})
    assert any("form_factor" in c.field_name for c in conflicts)


def test_excel_includes_linked_resale_price_listings_and_conflicts(tmp_path: Path):
    import openpyxl
    from rel_engine.models import ConflictRecord, VerifiedFinding
    from rel_engine.reports import export_excel

    sup_url = "https://www.newtownspares.com/817087-001"
    r = PartResearchResult(
        part_number="817087-001",
        original_description="SPS-DR SSD 1.92TB 6G 2.5 SATA RI PLP SCC",
        suppliers=[
            SupplierListing(supplier_name="Newtownspares", asking_price="$284.16", source_url=sup_url),
            SupplierListing(supplier_name="OtherShop", asking_price="$575.00", source_url="https://othershop.example/817087"),
        ],
        conflicts=[ConflictRecord(part_number="817087-001", field_name="physical_check (form_factor)", claims=[], note='Check physical item! 2.5"/SFF vs 3.5"/LFF')],
    )
    out = export_excel([r], tmp_path / "audit.xlsx")
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Parts", "Price Listings", "Conflicts & Checks", "Potential Buyers"]
    ws = wb["Parts"]
    assert ws["K3"].hyperlink is not None and ws["K3"].hyperlink.target == sup_url
    assert ws["V3"].value == "CHECK CONFLICT"
    ws_pl = wb["Price Listings"]
    assert ws_pl.max_row == 3
    ws_pb = wb["Potential Buyers"]
    # L3: Zero hardcoded product-specific buyback lists should be injected into Potential Buyers
    all_pb_names = [ws_pb.cell(row, 2).value for row in range(2, ws_pb.max_row + 1)]
    assert "exIT Technologies" not in all_pb_names
    assert "ServerPartDeals" not in all_pb_names
