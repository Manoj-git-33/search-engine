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
