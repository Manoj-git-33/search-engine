"""Tests proving the engine is product-agnostic across diverse items and countries/languages:
SSD (US/en), Bearing (DE/de), PLC (JP/ja), Car part (FR/fr)."""

from __future__ import annotations

import gc
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl

from rel_engine.dynamic_extractor import (
    ProductUnderstanding,
    build_dynamic_product,
    extract_html_spec_pairs,
    extract_jsonld_facts,
    extract_product_facts_with_ai,
    is_official_brand_domain,
    plan_localized_queries,
    understand_product,
    verify_fact,
    verify_replacement,
)
from rel_engine.fx import clear_memory_cache, fetch_daily_rates
from rel_engine.locale_registry import get_locale
from rel_engine.models import Fact, PartResearchResult
from rel_engine.pricing import parse_price_with_currency, to_eur
from rel_engine.reports import export_excel, export_pdf
from rel_engine.storage import Storage


def test_four_diverse_products_localized_queries():
    # 1. SSD (US / English)
    u_ssd = understand_product(
        "MZ7L3960HCJR-00A07",
        "Enterprise 960GB SATA SSD",
        ai_fn=lambda _: {
            "category": "Solid State Drive",
            "brand": "Samsung",
            "key_specs": ["capacity", "interface", "form factor"],
            "aliases": ["PM893"],
        },
    )
    q_us = plan_localized_queries("MZ7L3960HCJR-00A07", "960GB SATA SSD", u_ssd, ["US"])
    assert any(q.gl == "us" and q.hl == "en" and "price" in q.query for q in q_us)
    assert any(q.purpose == "buyers" and "Solid State Drive" in q.query for q in q_us)

    # 2. Bearing (Germany / German)
    u_brg = ProductUnderstanding(category="Ball Bearing", brand="SKF", key_specs=["bore diameter", "outer diameter", "width"])
    q_de = plan_localized_queries("6205-2RSH", "Deep groove ball bearing", u_brg, ["DE"])
    assert any(q.gl == "de" and q.hl == "de" and "Preis" in q.query for q in q_de)
    assert any(q.gl == "de" and "Datenblatt" in q.query for q in q_de)
    assert any(q.gl == "de" and "Ersatz" in q.query for q in q_de)

    # 3. PLC (Japan / Japanese)
    u_plc = ProductUnderstanding(category="Programmable Logic Controller", brand="Siemens", key_specs=["supply voltage", "digital inputs"])
    q_jp = plan_localized_queries("6ES7214-1AG40-0XB0", "PLC CPU 1214C", u_plc, ["JP"], official_domain="siemens.com")
    assert any(q.purpose == "official" and "site:siemens.com" in q.query for q in q_jp)
    assert any(q.gl == "jp" and q.hl == "ja" and "価格" in q.query for q in q_jp)
    assert any(q.gl == "jp" and "代替" in q.query for q in q_jp)

    # 4. Car part (France / French)
    u_car = ProductUnderstanding(category="Brake Pad Set", brand="Bosch", key_specs=["width", "thickness", "fitting position"])
    q_fr = plan_localized_queries("0 986 494 660", "Disc brake pad set", u_car, ["FR"])
    assert any(q.gl == "fr" and q.hl == "fr" and "prix" in q.query for q in q_fr)
    assert any(q.gl == "fr" and "fiche technique" in q.query for q in q_fr)
    assert any(q.gl == "fr" and "remplacement" in q.query for q in q_fr)


def test_open_schema_jsonld_html_tables_and_ai_verification():
    # Bearing HTML with JSON-LD additionalProperty + HTML spec table + German replacement
    bearing_html = """
    <html><head>
      <script type="application/ld+json">{
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "6205-2RSH Ball Bearing",
        "mpn": "6205-2RSH",
        "brand": {"@type": "Brand", "name": "SKF"},
        "category": "Deep Groove Ball Bearing",
        "additionalProperty": [
          {"@type": "PropertyValue", "name": "Bore diameter", "value": "25", "unitText": "mm"}
        ]
      }</script>
    </head><body>
      <h1>SKF 6205-2RSH Ball Bearing</h1>
      <p>Bore diameter: 25 mm. Ersatz für 6205-2RS1.</p>
      <table>
        <tr><th>Outer diameter</th><td>52 mm</td></tr>
        <tr><th>Width</th><td>15 mm</td></tr>
      </table>
    </body></html>
    """
    page_text = "SKF 6205-2RSH Ball Bearing. Bore diameter: 25 mm. Ersatz für 6205-2RS1. Outer diameter 52 mm Width 15 mm"

    brand, cat, j_facts = extract_jsonld_facts(bearing_html, "6205-2RSH", "https://www.skf.com/6205", "2027-01-02T00:00:00Z")
    assert brand == "SKF"
    assert cat == "Deep Groove Ball Bearing"
    t_facts = extract_html_spec_pairs(bearing_html, "6205-2RSH", "https://www.skf.com/6205", "2027-01-02T00:00:00Z")
    all_verified = [vf for f in (j_facts + t_facts) if (vf := verify_fact(f, "6205-2RSH", page_text)).verified]
    names = {f.name for f in all_verified}
    assert {"bore diameter", "outer diameter", "width"}.issubset(names)

    # Replacement verified strictly by explicit multilingual phrase (no HPE -B21/-001 rule!)
    ok_de, _ = verify_replacement("6205-2RS1", "Ersatz für 6205-2RS1", "6205-2RSH", page_text)
    assert ok_de is True
    ok_ja, _ = verify_replacement("6ES7214-1AG31-0XB0", "代替 6ES7214-1AG31-0XB0", "6ES7214-1AG40-0XB0", "PLC 6ES7214-1AG40-0XB0 代替 6ES7214-1AG31-0XB0")
    assert ok_ja is True
    ok_fr, _ = verify_replacement("BP-1234", "remplace BP-1234", "0 986 494 660", "Plaquettes 0 986 494 660 remplace BP-1234")
    assert ok_fr is True

    # Rejects replacement WITHOUT explicit replacement phrase & rejects plain words
    bad_no_phrase, _ = verify_replacement("9999-ABC", "also sold 9999-ABC", "6205-2RSH", "6205-2RSH also sold 9999-ABC")
    assert bad_no_phrase is False
    bad_word, _ = verify_replacement("PRODUCTS", "Ersatz für PRODUCTS", "6205-2RSH", "6205-2RSH Ersatz für PRODUCTS")
    assert bad_word is False

    # Rejects hallucinated AI fact whose value is missing from its quote
    ai_brand, ai_cat, ai_facts, _ = extract_product_facts_with_ai(
        "6205-2RSH",
        "Bearing",
        "https://www.skf.com/6205",
        page_text,
        ai_fn=lambda _: {
            "brand": "SKF",
            "category": "Ball Bearing",
            "facts": [
                {"name": "bore diameter", "value": "25", "unit": "mm", "quote": "Bore diameter: 25 mm"},
                {"name": "speed rating", "value": "99999", "unit": "rpm", "quote": "Bore diameter: 25 mm"},
            ],
            "replacements": [],
        },
    )
    assert ai_brand == "SKF" and ai_cat == "Ball Bearing"
    assert verify_fact(ai_facts[0], "6205-2RSH", page_text).verified is True
    assert verify_fact(ai_facts[1], "6205-2RSH", page_text).verified is False


def test_daily_fx_api_caching_and_extra_currencies(tmp_path: Path):
    clear_memory_cache()
    cache_file = tmp_path / "fx.json"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "amount": 1.0,
        "base": "EUR",
        "date": "2027-01-02",
        "rates": {"USD": 1.20, "JPY": 160.0, "CHF": 0.95, "BRL": 6.0},
    }
    mock_cli = MagicMock()
    mock_cli.__enter__.return_value.get.return_value = mock_resp
    with patch("rel_engine.fx.httpx.Client", return_value=mock_cli):
        fx = fetch_daily_rates(cache_path=cache_file, force_refresh=True, allow_network=True)
    assert fx.rate_date == "2027-01-02"
    assert "frankfurter" in fx.source
    assert abs((fx.to_eur_factor("USD") or 0) - (1.0 / 1.20)) < 1e-6
    assert abs((fx.to_eur_factor("JPY") or 0) - (1.0 / 160.0)) < 1e-6
    assert cache_file.exists()

    # Currency parser handles JPY, CHF, BRL, KRW
    assert parse_price_with_currency("¥16,000")[:2] == (16000.0, "JPY")
    assert parse_price_with_currency("CHF 195.50")[:2] == (195.50, "CHF")
    assert parse_price_with_currency("R$ 645,00")[:2] == (645.0, "BRL")
    assert parse_price_with_currency("₩150,000")[:2] == (150000.0, "KRW")
    assert to_eur(16000.0, "JPY") is not None
    assert get_locale("JP").hl == "ja"
    clear_memory_cache()


def test_brand_domain_db_persistence_and_open_facts_reports(tmp_path: Path):
    assert is_official_brand_domain("SKF", "https://www.skf.com/group/products/6205-2RSH") is True
    assert is_official_brand_domain("Bosch", "https://www.boschaftermarket.com/de") is False
    assert is_official_brand_domain("Denso", "https://www.denso.co.jp/products") is True

    st = Storage(tmp_path / "brands.db")
    st.save_brand_domain("SKF", "skf.com", "https://www.skf.com/6205")
    assert st.get_brand_domain("skf") == "skf.com"
    assert st.list_brand_domains() == {"skf": "skf.com"}

    prod = build_dynamic_product(
        part_number="6205-2RSH",
        understanding=ProductUnderstanding(category="Ball Bearing", brand="SKF"),
        verified_facts=[
            Fact(
                name="bore diameter",
                value="25",
                unit="mm",
                quote="Bore diameter: 25 mm",
                source_url="https://www.skf.com/6205",
                verified=True,
            )
        ],
        replacement_numbers=["6205-2RS1"],
        search_queries=['"6205-2RSH" Datenblatt Spezifikation'],
        countries=["DE"],
        rate_date="2027-01-02",
        official_domain="skf.com",
    )
    res = PartResearchResult(part_number="6205-2RSH", original_description="Bearing", dynamic_product=prod)

    xlsx_path = export_excel([res], tmp_path / "dyn.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    assert "Dynamic Facts" in wb.sheetnames
    ws_df = wb["Dynamic Facts"]
    assert ws_df["B2"].value == "Ball Bearing"
    assert ws_df["D2"].value == "bore diameter"
    assert ws_df["E2"].value == "25"
    assert ws_df["F2"].value == "mm"

    pdf_path = export_pdf([res], tmp_path / "dyn.pdf")
    assert pdf_path.exists() and pdf_path.stat().st_size > 1000
    del st
    gc.collect()
