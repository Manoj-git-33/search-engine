"""Regression tests covering the feature-ui-keerthi code review fixes (S1-S8, M1-M12, L1-L10)
and zero-hardcoding dynamic product behavior."""

from __future__ import annotations

import gc
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl

from rel_engine.buyers import score_and_classify_buyers
from rel_engine.electromind_bridge import _parse_usd, run_electromind_analysis
from rel_engine.hybrid_verify import normalize_condition
from rel_engine.ingest import ingest_file, normalize_part_number
from rel_engine.market_analysis import analyze_part_market
from rel_engine.models import (
    AlternativePart,
    PartDetails,
    PartInput,
    PartResearchResult,
    RawFactClaim,
    SensitiveRecord,
    SourceEvidence,
    SupplierListing,
    VerificationStatus,
    VerifiedFinding,
)
from rel_engine.pricing import parse_price_with_currency
from rel_engine.reports import (
    _format_resale_value,
    _lowest_resale_with_source,
    _regional_presence_summary,
    build_rel_summary_rows,
    export_excel,
    export_pdf,
)
from rel_engine.research import DemoResearchProvider, LiveResearchProvider, _registrable_domain
from rel_engine.storage import Storage
from rel_engine.verifier import verify_claims


def test_m4_currency_parsing_rejects_bearings_and_rs485_and_handles_regional_dollars():
    assert parse_price_with_currency("SKF 6205-2RS bearing")[0] is None
    assert parse_price_with_currency("Modbus RS 485 interface")[0] is None
    assert parse_price_with_currency("Drivers 5 pack")[0] is None
    assert parse_price_with_currency("A$1,250.50")[:2] == (1250.50, "AUD")
    assert parse_price_with_currency("C$890.00")[:2] == (890.00, "CAD")
    assert parse_price_with_currency("HK$2,400")[:2] == (2400.0, "HKD")
    assert parse_price_with_currency("S$315.25")[:2] == (315.25, "SGD")
    assert parse_price_with_currency("4.560,30 €")[:2] == (4560.30, "EUR")
    assert parse_price_with_currency("₹12,499.00")[:2] == (12499.0, "INR")


def test_m1_demo_generic_returns_empty_and_no_example_com():
    demo = DemoResearchProvider()
    claims, pages = demo.research_part(PartInput(row_number=1, part_number="UNKNOWN-XYZ-9999", description="Widget sensor"), ["US"])
    assert claims == []
    assert pages == {}


def test_m3_prefers_now_sale_price_over_was_msrp():
    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    text = "ABC-1234 industrial controller. Was $999.00 MSRP. Now $499.00 in stock."
    claims = prov._extract_deterministic(
        "ABC-1234",
        "https://shop.example.test/abc-1234",
        "ABC-1234 controller",
        text,
        description="Industrial controller",
    )
    sup = [c for c in claims if c.category == "supplier"]
    assert sup and sup[0].value["asking_price"] == "$499.00"


def test_m9_registrable_domain_keeps_distinct_co_uk_sites():
    assert _registrable_domain("https://www.alpha.co.uk/item/1") == "alpha.co.uk"
    assert _registrable_domain("https://shop.beta.co.uk/item/1") == "beta.co.uk"
    assert _registrable_domain("https://www.alpha.co.uk/x") != _registrable_domain("https://www.beta.co.uk/x")
    assert _registrable_domain("https://parts.vendor.com.au/p") == "vendor.com.au"


def test_m10_negation_lifecycle_and_unused_condition_and_alt_capacity():
    assert normalize_condition("Unused sealed box") == "New"
    assert normalize_condition("Used tested item") == "Used"
    assert normalize_condition("Used tested pull") == "Pulled"

    prov = LiveResearchProvider()
    prov._fetched_at_map = {}
    prov._jsonld_cache = {}
    claims = prov._extract_deterministic(
        "XYZ-500",
        "https://maker.example.test/xyz-500",
        "XYZ-500 drive",
        "XYZ-500 1.6TB SATA SSD is active and never discontinued.",
        description="1.6TB SATA SSD",
    )
    life = [c.value for c in claims if c.field_name == "in_production"]
    assert life and "yes" in str(life[0]).lower()

    # 960GB SATA SSD must NOT be matched as an alternative to 1.6TB SATA SSD
    alt_claims = prov._extract_deterministic(
        "XYZ-500",
        "https://other.example.test/other-ssd",
        "OtherBrand 960GB SATA SSD",
        "OtherBrand 960GB SATA SSD enterprise drive $299.00 in stock.",
        description="1.6TB SATA SSD enterprise drive",
    )
    assert not [c for c in alt_claims if c.category == "alternative"]


def test_dynamic_jsonld_brand_and_price_for_unknown_manufacturer():
    prov = LiveResearchProvider()
    url = "https://store.example.test/novabrand-z9"
    prov._fetched_at_map = {url: "2027-01-02T00:00:00+00:00"}
    prov._jsonld_cache = {
        url: {
            "name": "NovaBrand Sensor Z9-100",
            "mpn": "Z9-100",
            "brand": "NovaBrand",
            "price": 185.50,
            "currency": "EUR",
            "availability": "InStock",
            "condition": "NewCondition",
        }
    }
    text = "NovaBrand Sensor Z9-100 optical switch. Price €185.50 in stock."
    claims = prov._extract_deterministic("Z9-100", url, "NovaBrand Sensor Z9-100", text, description="Optical switch")
    mfg = [c for c in claims if c.category == "manufacturer"]
    assert mfg and mfg[0].value["name"] == "NovaBrand"
    sup = [c for c in claims if c.category == "supplier"]
    assert sup and "185.50" in sup[0].value["asking_price"]

    verified, rejected, _ = verify_claims("Z9-100", "Optical switch", claims, {url: text})
    assert any(v.category == "manufacturer" and v.value["name"] == "NovaBrand" for v in verified)
    assert any(v.category == "supplier" for v in verified)
    assert not rejected


def test_m6_verifier_rejects_value_not_in_snippet():
    url = "https://source.example.test/part1"
    page = "Part P999-01 valve unit. Acme Corp supplies standard valves. Price $120.00."
    ev = SourceEvidence(
        source_url=url,
        source_type="public",
        snippet="Part P999-01 valve unit.",
        fetched_at="2027-01-02T00:00:00+00:00",
    )
    claims = [
        RawFactClaim(
            category="buyer",
            field_name="buyer",
            value={"company_name": "Fake Buyer Ltd", "country": "US"},
            evidence=ev,
        ),
        RawFactClaim(
            category="supplier",
            field_name="supplier",
            value={"supplier_name": "Shop", "asking_price": "$999.00"},
            evidence=ev,
        ),
        RawFactClaim(
            category="manufacturer",
            field_name="manufacturer",
            value={"name": "CompletelyDifferentBrand", "country": "US"},
            evidence=ev,
        ),
    ]
    verified, rejected, _ = verify_claims("P999-01", "Valve unit", claims, {url: page})
    assert not verified
    assert len(rejected) == 3


def test_m8_review_finding_reject_rebuilds_result_and_keeps_updated_at(tmp_path: Path):
    st = Storage(tmp_path / "test.db")
    url = "https://shop.example.test/p1"
    orig_ts = "2026-12-20T10:00:00+00:00"

    f1 = VerifiedFinding(
        finding_id="f-sup-1",
        part_number="P123",
        category="supplier",
        field_name="supplier",
        value={"supplier_name": "BadShop", "country": "US", "asking_price": "$500.00", "stock": "5"},
        evidence=SourceEvidence(source_url=url, source_type="supplier", snippet="BadShop P123 $500.00", fetched_at=orig_ts),
        status=VerificationStatus.VERIFIED,
    )
    r = PartResearchResult(
        part_number="P123",
        original_description="Test valve",
        suppliers=[SupplierListing(supplier_name="BadShop", country="US", asking_price="$500.00", source_url=url)],
        findings=[f1],
        updated_at=orig_ts,
    )
    st.save_part_result(r)
    ok = st.review_finding("P123", "f-sup-1", approve=False, reviewer="admin")
    assert ok is True
    updated = st.get_part_result("P123")
    assert updated is not None
    assert updated.suppliers == []
    assert updated.updated_at == orig_ts
    del st
    gc.collect()


def test_s3_gemini_key_sent_in_header_not_url():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "Market summary"}]}, "groundingMetadata": {}}]}
    with patch("rel_engine.market_analysis.httpx.post", return_value=mock_resp) as mp:
        analyze_part_market("P123", "Widget", ["US"], api_key="SECRET-TEST-KEY-123")
        call_args = mp.call_args
        assert "SECRET-TEST-KEY-123" not in str(call_args.args[0])
        assert call_args.kwargs["headers"]["x-goog-api-key"] == "SECRET-TEST-KEY-123"


def test_s4_s5_and_pn_dedup(tmp_path: Path):
    # S5: headerless file rejected
    no_hdr = tmp_path / "no_hdr.csv"
    no_hdr.write_text("ABC123,Valve,10\nDEF456,Pump,5\n", encoding="utf-8")
    try:
        ingest_file(no_hdr)
        raise AssertionError("Expected ValueError for missing header")
    except ValueError:
        pass

    # S4: price column never read as description; "Part Numbers" alias works
    csv_p = tmp_path / "parts.csv"
    csv_p.write_text("Part Numbers,Unit Price,QTY\nAB-12,500,2\nAB12,600,3\nA/B-12,700,4\n", encoding="utf-8")
    ing = ingest_file(csv_p)
    assert len(ing.valid_parts) == 3
    assert all(p.description == "" for p in ing.valid_parts)
    assert normalize_part_number("AB-12") != normalize_part_number("AB12")
    assert normalize_part_number("AB-12") != normalize_part_number("A/B-12")


def test_s6_merge_sensitive_preserves_admin_fields(tmp_path: Path):
    st = Storage(tmp_path / "sens.db")
    st.save_sensitive("P1", SensitiveRecord(part_number="P1", cost="125", sales="250", bidder="Acme", extra={"QTY": "5"}))
    st.merge_sensitive("P1", SensitiveRecord(part_number="P1", cost=None, sales=None, bidder=None, extra={"QTY": "8"}))
    got = st.get_sensitive("P1")
    assert got is not None
    assert got.cost == "125"
    assert got.sales == "250"
    assert got.bidder == "Acme"
    assert got.extra["QTY"] == "8"
    del st
    gc.collect()


def test_l1_l5_l6_l10_m11_m12_reports_and_bridge(tmp_path: Path):
    # L1: buyer with unknown country is kept even when country filter is set
    vf_buyer = VerifiedFinding(
        finding_id="b1",
        part_number="P100",
        category="buyer",
        field_name="buyer",
        value={"company_name": "Global Plant GmbH", "country": "Not found", "machines_linked": []},
        evidence=SourceEvidence(
            source_url="https://plant.example.test/news",
            source_type="buyer",
            snippet="Global Plant GmbH uses part P100 in maintenance.",
            fetched_at="2027-01-02T00:00:00+00:00",
        ),
        status=VerificationStatus.VERIFIED,
    )
    buyers = score_and_classify_buyers([vf_buyer], machines=[], countries=["US"])
    assert len(buyers) == 1 and buyers[0].country == "Not found"

    # L5: ".industrial" must NOT be classified as Asia
    r_ind = PartResearchResult(
        part_number="P100",
        details=PartDetails(source_urls=["https://catalog.industrial/item/p100"]),
        suppliers=[SupplierListing(supplier_name="ShopA", asking_price="$100.00", source_url="https://shopa.com/p100")],
        alternatives=[AlternativePart(part_number="ALT-1", reason="$5.00 alt", source_url="https://alt.com/1")],
    )
    reg_sum = _regional_presence_summary(r_ind)
    assert "Asia: 0" in reg_sum

    # L6: alt price must NOT leak into exact-PN lowest resale
    r_alt_only = PartResearchResult(
        part_number="P101",
        alternatives=[AlternativePart(part_number="ALT-1", reason="$99.00", source_url="https://alt.com/1")],
    )
    assert _lowest_resale_with_source(r_alt_only) == (None, "")

    # M11: mixed currencies converted in PDF summary range using active daily FX rate (not hardcoded €86.00)
    from rel_engine.pricing import to_eur
    r_mix = PartResearchResult(
        part_number="P102",
        suppliers=[
            SupplierListing(supplier_name="US", asking_price="$100.00", source_url="https://us.test/1"),
            SupplierListing(supplier_name="EU", asking_price="€200.00", source_url="https://eu.test/1"),
        ],
    )
    expected_usd_eur = to_eur(100.0, "USD")
    assert expected_usd_eur is not None
    res_txt = _format_resale_value(r_mix)
    assert f"€{expected_usd_eur:,.2f}" in res_txt and "€200.00" in res_txt

    # M12: missing internal QTY shows "Not provided", not supplier stock
    rows = build_rel_summary_rows(
        [PartResearchResult(part_number="P103", suppliers=[SupplierListing(supplier_name="S", stock="99 in stock", source_url="https://s.test/1")])],
        storage=None,
        show_sensitive=False,
    )
    assert rows[0][3] == "Not provided"

    # L10: plain numeric cost/sales parse cleanly for margin
    assert _parse_usd("50") == 50.0
    assert _parse_usd("80") == 80.0

    # M7: compatibility checks listing snippet (SATA), not self-description (SAS)
    with patch("rel_engine.electromind_bridge._ask_qwen_json", return_value=None):
        analysis = run_electromind_analysis(
            PartResearchResult(
                part_number="SAS-1",
                original_description="1.92TB SAS SSD",
                suppliers=[SupplierListing(supplier_name="S", asking_price="$300.00", source_url="https://s.test/1")],
                findings=[
                    VerifiedFinding(
                        finding_id="vf1",
                        part_number="SAS-1",
                        category="supplier",
                        field_name="supplier",
                        value={"supplier_name": "S", "asking_price": "$300.00"},
                        evidence=SourceEvidence(source_url="https://s.test/1", source_type="supplier", snippet="1.92TB SATA SSD $300.00", fetched_at="2027-01-02T00:00:00+00:00"),
                        status=VerificationStatus.VERIFIED,
                    )
                ],
            ),
            sensitive=SensitiveRecord(part_number="SAS-1", cost="50", sales="80"),
            show_sensitive=True,
        )
    assert analysis.compatibility_audits and analysis.compatibility_audits[0].match_type != "exact_product_match"
    assert analysis.profit_margin_pct is not None and abs(analysis.profit_margin_pct - 37.5) < 0.1

    # L2 + L3 + L4: Excel & PDF honest outputs
    st = Storage(tmp_path / "exp.db")
    st.save_sensitive("P102", SensitiveRecord(part_number="P102", cost="$100", sales=None))
    xlsx_out = export_excel([r_mix], tmp_path / "out.xlsx", storage=st, show_sensitive=True)
    wb = openpyxl.load_workbook(xlsx_out)
    # M11: $100 cost converted to EUR using active daily FX rate (not €100.00)
    assert abs(float(wb["Parts"]["E3"].value) - expected_usd_eur) < 0.01
    # L3: zero hardcoded buyback directory
    pb_names = [wb["Potential Buyers"].cell(i, 2).value for i in range(2, wb["Potential Buyers"].max_row + 1)]
    assert "exIT Technologies" not in pb_names
    assert "ServerPartDeals" not in pb_names
    # L4: no stale hardcoded notes
    all_notes = " ".join(str(wb["Parts"].cell(i, j).value or "") for i in range(1, wb["Parts"].max_row + 1) for j in range(1, 12))
    assert "older eBay.de" not in all_notes
    assert "my searches" not in all_notes

    pdf_out = export_pdf([r_mix], tmp_path / "out.pdf")
    assert pdf_out.exists() and pdf_out.stat().st_size > 1000
    del st
    gc.collect()
