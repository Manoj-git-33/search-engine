"""End-to-end tests for REL Group - Global Intelligence CLI Engine."""

from __future__ import annotations

from pathlib import Path

import pytest
import xlsxwriter
from typer.testing import CliRunner

from rel_engine.buyers import score_and_classify_buyers
from rel_engine.cli import app
from rel_engine.ingest import ingest_file
from rel_engine.models import (
    BuyerType,
    PartInput,
    RawFactClaim,
    SensitiveRecord,
    SourceAuthority,
    SourceEvidence,
    UserRole,
)
from rel_engine.research import (
    DemoResearchProvider,
    LiveResearchProvider,
    SensitiveDataLeakError,
    assert_no_sensitive_leak,
    build_safe_query,
)
from rel_engine.storage import Storage
from rel_engine.verifier import build_part_result, verify_claims

runner = CliRunner()


def _create_test_xlsx(path: Path) -> Path:
    wb = xlsxwriter.Workbook(str(path))
    ws = wb.add_worksheet("Parts")
    ws.write_row(0, 0, ["Part Number", "Description", "Cost", "Sales", "Bidder"])
    ws.write_row(1, 0, ["SKF-6205-2RS", "Deep groove ball bearing", "9.50", "16.00", "SecretBidder"])
    ws.write_row(2, 0, ["DELL-0X79H3", "PowerEdge R740 system board", "290.00", "450.00", "BidderB"])
    ws.write_row(3, 0, ["SKF-6205-2RS", "Duplicate row", "9.50", "16.00", "SecretBidder"])
    ws.write_row(4, 0, ["", "Missing PN row", "1.00", "2.00", "BidderC"])
    ws.write_row(5, 0, ["UNKNOWN-9999", "", "10.00", "20.00", "BidderD"])
    wb.close()
    return path


def test_ingest_validation_and_sensitive_isolation(tmp_path: Path) -> None:
    xlsx = _create_test_xlsx(tmp_path / "parts.xlsx")
    original_bytes = xlsx.read_bytes()

    result = ingest_file(xlsx)
    assert xlsx.read_bytes() == original_bytes  # Original file untouched
    assert len(result.valid_parts) == 3
    assert len(result.issues) == 3  # 1 duplicate, 1 missing PN, 1 missing desc
    assert set(result.sensitive_columns_detected) == {"Cost", "Sales", "Bidder"}
    assert result.valid_parts[0].sensitive.cost == "9.50"
    assert result.valid_parts[0].sensitive.bidder == "SecretBidder"


def test_sensitive_data_never_in_search_query() -> None:
    part = PartInput(
        row_number=2,
        part_number="SKF-6205-2RS",
        description="Deep groove ball bearing",
        sensitive=SensitiveRecord(cost="9.50", sales="16.00", bidder="SecretBidder"),
    )
    q = build_safe_query(part)
    assert "SecretBidder" not in q
    assert "9.50" not in q

    with pytest.raises(SensitiveDataLeakError):
        assert_no_sensitive_leak("SKF-6205-2RS SecretBidder", part.sensitive)


def test_verification_gate_rejects_unbacked_and_flags_conflicts() -> None:
    provider = DemoResearchProvider()
    part_skf = PartInput(row_number=2, part_number="SKF-6205-2RS", description="Bearing")
    claims, pages = provider.research_part(part_skf, ["IN", "DE", "US"])
    verified, rejected, conflicts = verify_claims("SKF-6205-2RS", "Bearing", claims, pages)

    assert len(rejected) == 1
    assert "not found on source page" in (rejected[0].rejection_reason or "").lower()
    assert len(verified) > 5
    assert len(conflicts) == 0

    part_dell = PartInput(row_number=3, part_number="DELL-0X79H3", description="System Board")
    d_claims, d_pages = provider.research_part(part_dell, ["UK", "US"])
    d_ver, d_rej, d_conf = verify_claims("DELL-0X79H3", "System Board", d_claims, d_pages)
    assert len(d_conf) == 1
    assert d_conf[0].field_name == "in_production"


def test_unknown_part_returns_not_found() -> None:
    provider = DemoResearchProvider()
    part = PartInput(row_number=6, part_number="UNKNOWN-9999", description="")
    claims, pages = provider.research_part(part, ["US"])
    verified, rejected, conflicts = verify_claims("UNKNOWN-9999", "", claims, pages)
    res = build_part_result("UNKNOWN-9999", "", verified, rejected, conflicts)
    assert res.details.product_name == "Not found"
    assert res.manufacturer.name == "Not found"


def test_buyer_classification_scoring_and_country_filter() -> None:
    provider = DemoResearchProvider()
    part = PartInput(row_number=2, part_number="SKF-6205-2RS", description="Bearing")
    claims, pages = provider.research_part(part, ["IN", "DE", "AE"])
    verified, _, _ = verify_claims("SKF-6205-2RS", "Bearing", claims, pages)
    leads = score_and_classify_buyers(verified, ["CNC spindles"], ["IN", "DE"])

    assert len(leads) == 2  # AE filtered out
    assert leads[0].buyer_type == BuyerType.CONFIRMED
    assert leads[1].buyer_type == BuyerType.PROBABLE
    assert leads[0].score > leads[1].score


def test_storage_auth_and_cli_end_to_end(tmp_path: Path) -> None:
    xlsx = _create_test_xlsx(tmp_path / "sample.xlsx")
    db = tmp_path / "test.db"
    out_dir = tmp_path / "reports"

    # Viewer cannot run research
    res_viewer = runner.invoke(app, ["run", str(xlsx), "--user", "viewer", "--db", str(db)])
    assert res_viewer.exit_code == 1

    # Analyst can run research
    res_run = runner.invoke(
        app,
        ["run", str(xlsx), "--countries", "US,UK,DE,IN", "--user", "analyst", "--db", str(db)],
    )
    assert res_run.exit_code == 0, res_run.output
    assert "Run #1 complete" in res_run.output

    # Admin sees sensitive data on inspect; analyst does not
    res_admin = runner.invoke(app, ["inspect", "SKF-6205-2RS", "--user", "admin", "--db", str(db)])
    assert res_admin.exit_code == 0
    assert "SecretBidder" in res_admin.output

    res_analyst = runner.invoke(app, ["inspect", "SKF-6205-2RS", "--user", "analyst", "--db", str(db)])
    assert res_analyst.exit_code == 0
    assert "SecretBidder" not in res_analyst.output

    # Human review approve
    res_rev = runner.invoke(
        app, ["review", "SKF-6205-2RS", "F-001", "--approve", "--user", "analyst", "--db", str(db)]
    )
    assert res_rev.exit_code == 0

    # Export Excel & PDF
    res_exp = runner.invoke(
        app, ["export", "--format", "both", "--out-dir", str(out_dir), "--db", str(db)]
    )
    assert res_exp.exit_code == 0
    assert (out_dir / "rel_intelligence_report.xlsx").exists()
    assert (out_dir / "rel_intelligence_report.pdf").exists()

    # Check auth passwords
    st = Storage(db)
    assert st.authenticate("admin", "admin123") == UserRole.ADMIN
    assert st.authenticate("admin", "wrong") is None


def test_single_part_lookup_cli(tmp_path: Path) -> None:
    db = tmp_path / "lookup.db"
    out_dir = tmp_path / "reports"
    res = runner.invoke(
        app,
        ["lookup", "SKF-6205-2RS", "--countries", "IN,DE", "--provider", "demo", "--out-dir", str(out_dir), "--db", str(db)],
    )
    assert res.exit_code == 0, res.output
    assert "SKF Group" in res.output
    assert "Apex" in res.output
    assert (out_dir / "SKF-6205-2RS_report.xlsx").exists()
    saved = Storage(db).get_part_result("SKF-6205-2RS")
    assert saved is not None
    assert saved.buyers[0].company_name == "Apex Industrial Pumps Ltd"


def test_live_ddg_uddg_url_extraction() -> None:
    prov = LiveResearchProvider()
    raw = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fmall.industry.siemens.com%2Ftest&rut=abc"
    assert prov._extract_ddg_url(raw) == "https://mall.industry.siemens.com/test"
    assert prov._extract_ddg_url("https://example.com/part") == "https://example.com/part"


def test_authority_spec_conflict_compatible_maker_and_buyer_noise_filter() -> None:
    # 1. Authority-weighted OEM + 2. Spec conflict (64GB vs 128GB) + 4. Independent domain count
    pages = {
        "https://support.hpe.com/doc/868845-001": "HPE 868845-001 128GB PC4-2666V-L LRDIMM",
        "https://empr.example.com/868845-001": "868845-001 64GB DDR4 memory module",
        "https://reseller.example.com/dell-cross": "Dell 868845-001 compatible 128GB",
    }
    claims = [
        RawFactClaim(
            category="manufacturer",
            field_name="manufacturer",
            value={"name": "Hewlett Packard Enterprise (HPE)", "country": "US", "website": "https://www.hpe.com"},
            evidence=SourceEvidence(
                source_url="https://support.hpe.com/doc/868845-001",
                snippet="HPE 868845-001",
                authority_tier=SourceAuthority.OFFICIAL_OEM,
                source_domain="hpe.com",
            ),
        ),
        RawFactClaim(
            category="manufacturer",
            field_name="manufacturer",
            value={"name": "Dell Technologies", "country": "US", "website": "https://www.dell.com"},
            evidence=SourceEvidence(
                source_url="https://reseller.example.com/dell-cross",
                snippet="Dell 868845-001",
                authority_tier=SourceAuthority.RESELLER,
                source_domain="example.com",
            ),
        ),
        RawFactClaim(
            category="part_detail",
            field_name="specifications",
            value="128GB PC4-2666V-L LRDIMM",
            evidence=SourceEvidence(
                source_url="https://support.hpe.com/doc/868845-001",
                snippet="128GB PC4-2666V-L LRDIMM",
                authority_tier=SourceAuthority.OFFICIAL_OEM,
                source_domain="hpe.com",
            ),
        ),
        RawFactClaim(
            category="part_detail",
            field_name="specifications",
            value="64GB DDR4 memory module",
            evidence=SourceEvidence(
                source_url="https://empr.example.com/868845-001",
                snippet="64GB DDR4 memory module",
                authority_tier=SourceAuthority.RESELLER,
                source_domain="example.com",
            ),
        ),
    ]
    verified, rejected, conflicts = verify_claims("868845-001", "", claims, pages)
    res = build_part_result("868845-001", "", verified, rejected, conflicts)

    assert res.manufacturer.name == "Hewlett Packard Enterprise (HPE)"
    assert any("specifications (capacity)" in c.field_name for c in res.conflicts)
    assert "CONFLICT" in res.details.specifications
    assert res.unique_urls_count == 3
    assert res.independent_sources_count == 2  # hpe.com + example.com
    assert res.independent_confirmations_count == 4

    # Reseller claims are marked 'corroborated' (not 'verified' on OEM authority)
    from rel_engine.models import VerificationStatus
    reseller_mfg = [f for f in res.findings if f.evidence.authority_tier == SourceAuthority.RESELLER and f.category == "manufacturer"]
    assert reseller_mfg[0].status == VerificationStatus.CONFLICT  # conflicted, while unconflicted reseller is corroborated

    # 3. Buyer noise filtered + 5. Compatible manufacturer separated
    prov = LiveResearchProvider()
    noisy_text = (
        "AddOn 868845-001-AM 128GB DDR4. View all Server Accessories Server Systems "
        "White Box Switches Network Operating Systems"
    )
    ext = prov._extract_deterministic(
        "868845-001", "https://www.compsource.com/buy/868845-001", "AddOn 868845-001", noisy_text
    )
    assert not any(c.category == "buyer" for c in ext)
    assert any(c.category == "compatible_manufacturer" and c.value == "AddOn" for c in ext)

    # Verify reseller non-conflicting finding gets CORROBORATED status
    v_res, _, _ = verify_claims("868845-001", "", ext, {"https://www.compsource.com/buy/868845-001": noisy_text})
    assert all(f.status == VerificationStatus.CORROBORATED for f in v_res)


def test_pc4_2666v_not_voltage_and_supplier_dedup_and_oem_title() -> None:
    pages = {
        "https://partsurfer.hpe.com/868845-001": "HPE 868845-001 128GB PC4-2666V-L LRDIMM",
        "https://www.harddrivesdirect.com/p1": "Harddrivesdirect 868845-001 Voltage 1.2V $2,235.95",
        "https://www.harddrivesdirect.com/p2": "Harddrivesdirect 868845-001 $2,235.95 001 in stock",
        "https://www.compudevices.com/p1": "Shop 868845-001-AM AddOn Server Memory $0 IN STOCK",
    }
    prov = LiveResearchProvider()
    all_claims = []
    for url, txt in pages.items():
        all_claims.extend(prov._extract_deterministic("868845-001", url, txt[:45], txt))

    verified, rejected, conflicts = verify_claims("868845-001", "", all_claims, pages)
    res = build_part_result("868845-001", "", verified, rejected, conflicts)

    # PC4-2666V-L must NOT conflict with 1.2V
    assert not any("voltage" in c.field_name for c in res.conflicts)
    # Primary product name must NOT be the 'Shop 868845-001-AM AddOn...' title
    assert "AddOn" not in res.details.product_name
    # Harddrivesdirect deduplicated to 1 entry, and $0 mapped to 'Price unavailable'
    hdd = [s for s in res.suppliers if "harddrivesdirect.com" in s.supplier_name]
    assert len(hdd) == 1
    assert hdd[0].stock == "001 in stock"
    compu = [s for s in res.suppliers if "compudevices.com" in s.supplier_name]
    assert compu[0].asking_price == "Price unavailable"


def test_rel_summary_excel_13_headers(tmp_path: Path) -> None:
    import zipfile
    import xml.etree.ElementTree as ET
    from rel_engine.reports import REL_SUMMARY_HEADERS, export_excel

    provider = DemoResearchProvider()
    part = PartInput(
        row_number=2,
        part_number="SKF-6205-2RS",
        description="Bearing",
        sensitive=SensitiveRecord(cost="9.50", sales="16.00", extra={"QTY": "50"}),
    )
    claims, pages = provider.research_part(part, ["IN", "DE"])
    verified, rejected, conflicts = verify_claims("SKF-6205-2RS", "Bearing", claims, pages)
    res = build_part_result("SKF-6205-2RS", "Bearing", verified, rejected, conflicts)
    res.buyers = score_and_classify_buyers(verified, res.machines, ["IN", "DE"])

    db = tmp_path / "rel.db"
    st = Storage(db)
    st.save_sensitive("SKF-6205-2RS", part.sensitive)
    out = tmp_path / "rel_summary.xlsx"
    export_excel([res], out, storage=st, show_sensitive=True)

    assert out.exists()
    with zipfile.ZipFile(out, "r") as zf:
        strings = [
            "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml"))
        ]
    for h in REL_SUMMARY_HEADERS:
        assert h in strings
    assert "9.50" in strings
    assert "16.00" in strings



