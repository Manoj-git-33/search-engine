"""Tests for the REL Group 5-step hybrid pipeline verification rules."""

from __future__ import annotations

from pathlib import Path

from rel_engine.extractor import ExtractedField, PageExtraction
from rel_engine.hybrid_verify import (
    VerifiedOfferRow,
    exact_part_number_match,
    normalize_condition,
    quote_on_page,
    summarize_prices_by_condition,
    verify_extraction,
)
from scripts.pilot_5_parts import write_three_sheet_excel


def test_exact_part_number_does_not_match_suffix_variant() -> None:
    assert exact_part_number_match("P36649-001", "HPE P36649-001 1.6TB SAS SSD") is True
    assert exact_part_number_match("P36649-001", "HPE P36649-001-02 drive assembly") is False


def test_quote_verification_rejects_hallucinated_price() -> None:
    page = "HPE P36649-001 1.6TB SAS SSD. Price: USD 695.00. Seller: ServerSupply."
    ext = PageExtraction(
        model_used="test",
        price=ExtractedField(value=499.00, exact_quote="Price: USD 499.00"),
        seller=ExtractedField(value="ServerSupply", exact_quote="Seller: ServerSupply"),
    )
    res = verify_extraction("P36649-001", "1.6TB SAS SSD", "https://example.com/a", page, "snap.txt", ext)
    by_field = {e.field_name: e for e in res.evidence}
    assert by_field["seller"].status == "verified"
    assert by_field["price"].status == "rejected"
    assert res.offer is not None and res.offer.price is None


def test_spec_mismatch_flags_sata_for_sas_part() -> None:
    page = "HPE P36649-001 1.6TB SATA SSD Refurbished Price: USD 420.00 Seller: CheapParts."
    ext = PageExtraction(
        model_used="test",
        price=ExtractedField(value=420.0, exact_quote="Price: USD 420.00"),
        interface=ExtractedField(value="SATA", exact_quote="1.6TB SATA SSD"),
        condition=ExtractedField(value="Refurbished", exact_quote="Refurbished"),
        seller=ExtractedField(value="CheapParts", exact_quote="Seller: CheapParts"),
    )
    res = verify_extraction("P36649-001", "HPE 1.6TB SAS 12G SSD", "https://example.com/b", page, "snap.txt", ext)
    assert res.part_match is True
    assert any("SAS" in f and "SATA" in f for f in res.spec_flags)
    # Spec-flagged offers are excluded from price summaries
    assert summarize_prices_by_condition([res.offer]) == {}


def test_conditions_never_averaged_together_and_outlier_flagged() -> None:
    offers = [
        VerifiedOfferRow(part_number="X", price=100.0, currency="USD", condition="New", url="u1"),
        VerifiedOfferRow(part_number="X", price=110.0, currency="USD", condition="New", url="u2"),
        VerifiedOfferRow(part_number="X", price=500.0, currency="USD", condition="New", url="u3"),
        VerifiedOfferRow(part_number="X", price=60.0, currency="USD", condition="Refurbished", url="u4"),
    ]
    stats = summarize_prices_by_condition(offers)
    assert "New (USD)" in stats and "Refurbished (USD)" in stats
    assert stats["New (USD)"]["median"] == 110.0
    assert stats["Refurbished (USD)"]["median"] == 60.0
    assert offers[2].outlier_flag is True
    assert offers[0].outlier_flag is False


def test_normalize_condition_and_three_sheet_excel(tmp_path: Path) -> None:
    assert normalize_condition("Factory sealed new") == "New"
    assert normalize_condition("Seller refurbished") == "Refurbished"
    assert normalize_condition("Clean pull-out") == "Pulled"
    assert normalize_condition("Pre-owned") == "Used"
    out = write_three_sheet_excel(tmp_path / "pilot.xlsx", [{"S no": "1", "Part no": "P36649-001"}], [], [])
    assert out.exists() and out.stat().st_size > 1000
