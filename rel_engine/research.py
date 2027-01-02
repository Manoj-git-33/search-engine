"""Research providers (Demo & Live Web) with strict sensitive-data scrubbing."""

from __future__ import annotations

import os
import ssl
import re
import time
import warnings
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

_SSL_CTX = ssl.create_default_context()

from rel_engine.collectors.firecrawl import FirecrawlClient
from rel_engine.collectors.searxng import SearXNGClient
from rel_engine.hybrid_verify import exact_part_number_match
from rel_engine.multi_search import build_multi_queries, build_open_spec_query, parallel_discover
from rel_engine.dynamic_extractor import (
    build_dynamic_product,
    extract_html_spec_pairs,
    extract_jsonld_facts,
    is_official_brand_domain,
    plan_localized_queries,
    understand_product,
    verify_fact,
    verify_replacement,
)
from rel_engine.fx import fetch_daily_rates
from rel_engine.locale_registry import get_locale, has_replacement_phrase
from rel_engine.pricing import (
    detect_pack_size,
    extract_jsonld_product,
    find_all_prices,
    format_currency_amount,
)
from rel_engine.models import (
    PartInput,
    RawFactClaim,
    SensitiveRecord,
    SourceAuthority,
    SourceEvidence,
    utc_now_iso,
)


OEM_DOMAINS = (
    "hpe.com",
    "siemens.com",
    "dell.com",
    "skf.com",
    "abb.com",
    "se.com",
    "rockwellautomation.com",
    "omron.com",
    "festo.com",
    "bosch.com",
    "honeywell.com",
    "lenovo.com",
    "cisco.com",
)
DISTRIBUTOR_DOMAINS = (
    "digikey.com",
    "rs-online.com",
    "mouser.com",
    "tme.eu",
    "eetgroup.com",
    "shidirect.com",
    "shi.ca",
    "shi.com",
    "octopart.com",
    "provantage.com",
    "directdial.com",
    "westcoast.co.uk",
)
MARKETPLACE_DOMAINS = ("ebay.com", "amazon.com", "newegg.com", "scribd.com", "youtube.com")


_MULTIPART_SUFFIXES = (
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
    "co.in", "net.in", "org.in", "co.jp", "ne.jp", "co.nz", "com.br", "co.za", "com.sg",
)


def _registrable_domain(url: str) -> str:
    """Extract registrable domain properly for .co.uk, .com.au, .co.in, etc. (M9)."""
    netloc = urlparse(url).netloc.lower().split(":")[0]
    if netloc.startswith("www."):
        netloc = netloc[4:]
    parts = netloc.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _MULTIPART_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else netloc


def classify_source_authority(url: str) -> tuple[SourceAuthority, str]:
    """Classify a URL into an authority tier and normalized domain."""
    netloc = urlparse(url).netloc.lower().replace("www.", "")
    root_domain = _registrable_domain(url)
    if any(netloc == d or netloc.endswith("." + d) for d in OEM_DOMAINS):
        return SourceAuthority.OFFICIAL_OEM, root_domain
    if any(netloc == d or netloc.endswith("." + d) for d in DISTRIBUTOR_DOMAINS):
        return SourceAuthority.AUTHORIZED_DISTRIBUTOR, root_domain
    if any(netloc == d or netloc.endswith("." + d) for d in MARKETPLACE_DOMAINS):
        return SourceAuthority.MARKETPLACE, root_domain
    if netloc:
        return SourceAuthority.RESELLER, root_domain
    return SourceAuthority.PUBLIC, ""


class SensitiveDataLeakError(RuntimeError):
    """Raised if sensitive commercial data would be included in a web search."""


def assert_no_sensitive_leak(query: str, sensitive: SensitiveRecord) -> None:
    """Ensure cost, sales, and bidder values are never used in outbound queries."""
    forbidden_values = [
        sensitive.cost,
        sensitive.sales,
        sensitive.bidder,
        *sensitive.extra.values(),
    ]
    q_low = query.lower()
    for val in forbidden_values:
        if val is None:
            continue
        s_val = str(val).strip().lower()
        # Ignore short plain numbers (e.g. Cost=320 matching 3200MHz, or Qty=16 matching 16GB)
        if not s_val or (re.fullmatch(r"\d+(?:\.\d+)?", s_val) and len(s_val) <= 5):
            continue
        if len(s_val) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(s_val)}(?![a-z0-9])", q_low):
            raise SensitiveDataLeakError(
                f"Blocked outbound query: sensitive value '{val}' detected in query."
            )


def build_safe_query(part: PartInput) -> str:
    """Construct a public search query using ONLY part_number and description."""
    query = part.part_number.strip()
    if part.description.strip():
        # Use full concise description keywords (up to 12 words), never commercial columns
        desc_words = part.description.strip().split()[:12]
        query = f"{query} {' '.join(desc_words)}".strip()
    assert_no_sensitive_leak(query, part.sensitive)
    return query


class ResearchProvider(ABC):
    """Abstract base for part research providers."""

    name: str = "base"

    @abstractmethod
    def research_part(
        self, part: PartInput, countries: list[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        """Return (raw_claims, fetched_pages_by_url)."""


class DemoResearchProvider(ResearchProvider):
    """
    Offline deterministic provider with realistic public-web fixtures.
    Includes verified facts, an intentional source conflict, and an
    unbacked claim to exercise the verification gate in CLI tests.
    """

    name = "demo"

    def research_part(
        self, part: PartInput, countries: list[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        build_safe_query(part)  # Enforce data-protection check even in demo mode
        pn = part.part_number.strip().upper()
        country_set = {c.strip().upper() for c in countries if c.strip()}

        if pn == "SKF-6205-2RS":
            return self._fixture_skf_6205(country_set)
        if pn == "DELL-0X79H3":
            return self._fixture_dell_0x79h3(country_set)
        if pn == "SIEMENS-6ES7214-1AG40-0XB0":
            return self._fixture_siemens_plc(country_set)
        if pn.startswith("UNKNOWN"):
            return [], {}

        # Generic fallback for arbitrary part numbers in demo mode
        return self._fixture_generic(part, country_set)

    def _fixture_skf_6205(
        self, countries: set[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        pages = {
            "https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH": (
                "SKF 6205-2RSH Deep groove ball bearing with seals on both sides. "
                "Bore diameter 25 mm, Outside diameter 52 mm, Width 15 mm. "
                "Manufacturer: SKF Group, Country: Sweden, Website: https://www.skf.com. "
                "Status: In production (Active). Used in electric motors, industrial pumps, and CNC spindles. "
                "Matching numbers: 6205-2RS1, 6205-2RSH, 6205-2RS."
            ),
            "https://www.motion.com/products/sku/00123456": (
                "Motion Industries (US) - SKF 6205-2RS1 Deep Groove Ball Bearing. "
                "Asking price: USD 14.85. Condition: New OEM. Stock: 240 units in stock."
            ),
            "https://www.bearingboys.co.uk/6205-2RS-SKF-Bearing-1234.htm": (
                "BearingBoys UK - SKF 6205-2RS. Asking price: GBP 11.20. "
                "Condition: New. Stock: 85 available. Equivalent alternative: FAG 6205-2RSR (Schaeffler)."
            ),
            "https://tenders.example.in/award/motor-pump-2026": (
                "Public Tender Award: Apex Industrial Pumps Ltd (IN) procured 500x SKF-6205-2RS "
                "bearings for centrifugal pump overhaul."
            ),
            "https://cnc-service.example.de/about": (
                "Mechatronik GmbH (DE) specializes in repair and maintenance of CNC spindles "
                "and industrial electric motors."
            ),
            "https://industrial-dist.example.ae/catalog": (
                "Gulf Rotating Equipment LLC (AE) operates in industrial machinery distribution."
            ),
        }

        claims = [
            RawFactClaim(
                category="part_detail",
                field_name="product_name",
                value="Deep Groove Ball Bearing 6205-2RS",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="SKF 6205-2RSH Deep groove ball bearing with seals on both sides.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="part_type",
                value="Deep Groove Ball Bearing",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Deep groove ball bearing with seals on both sides.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="specifications",
                value="25 mm bore x 52 mm OD x 15 mm width, double-sealed",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Bore diameter 25 mm, Outside diameter 52 mm, Width 15 mm.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="uses",
                value="Electric motors, industrial pumps, and CNC spindles",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Used in electric motors, industrial pumps, and CNC spindles.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="in_production",
                value="Yes (Active)",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Status: In production (Active).",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="matching_number",
                field_name="matching_number",
                value="6205-2RS1",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Matching numbers: 6205-2RS1, 6205-2RSH, 6205-2RS.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="matching_number",
                field_name="matching_number",
                value="6205-2RSH",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Matching numbers: 6205-2RS1, 6205-2RSH, 6205-2RS.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="manufacturer",
                field_name="manufacturer",
                value={"name": "SKF Group", "country": "Sweden", "website": "https://www.skf.com"},
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Manufacturer: SKF Group, Country: Sweden, Website: https://www.skf.com.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="supplier",
                field_name="supplier",
                value={
                    "supplier_name": "Motion Industries",
                    "country": "US",
                    "asking_price": "USD 14.85",
                    "condition": "New OEM",
                    "stock": "240 units",
                },
                evidence=SourceEvidence(
                    source_url="https://www.motion.com/products/sku/00123456",
                    source_title="Motion Industries Catalog",
                    snippet="Asking price: USD 14.85. Condition: New OEM. Stock: 240 units in stock.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="supplier",
                field_name="supplier",
                value={
                    "supplier_name": "BearingBoys UK",
                    "country": "UK",
                    "asking_price": "GBP 11.20",
                    "condition": "New",
                    "stock": "85 available",
                },
                evidence=SourceEvidence(
                    source_url="https://www.bearingboys.co.uk/6205-2RS-SKF-Bearing-1234.htm",
                    source_title="BearingBoys UK",
                    snippet="Asking price: GBP 11.20. Condition: New. Stock: 85 available.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="alternative",
                field_name="alternative",
                value={
                    "part_number": "FAG 6205-2RSR",
                    "manufacturer": "Schaeffler",
                    "reason": "Direct dimensional & seal equivalent",
                },
                evidence=SourceEvidence(
                    source_url="https://www.bearingboys.co.uk/6205-2RS-SKF-Bearing-1234.htm",
                    source_title="BearingBoys UK",
                    snippet="Equivalent alternative: FAG 6205-2RSR (Schaeffler).",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="machine",
                field_name="machine",
                value="CNC spindles & industrial electric motors",
                evidence=SourceEvidence(
                    source_url="https://www.skf.com/group/products/rolling-bearings/ball-bearings/deep-groove-ball-bearings/productid-6205-2RSH",
                    source_title="SKF Official Product Catalog",
                    snippet="Used in electric motors, industrial pumps, and CNC spindles.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="buyer",
                field_name="buyer",
                value={
                    "company_name": "Apex Industrial Pumps Ltd",
                    "country": "IN",
                    "signal": "confirmed_purchase",
                    "machines_linked": ["Centrifugal Pumps"],
                },
                evidence=SourceEvidence(
                    source_url="https://tenders.example.in/award/motor-pump-2026",
                    source_title="Public Tender Award",
                    snippet="Apex Industrial Pumps Ltd (IN) procured 500x SKF-6205-2RS bearings",
                    domain_type="tender",
                ),
            ),
            RawFactClaim(
                category="buyer",
                field_name="buyer",
                value={
                    "company_name": "Mechatronik GmbH",
                    "country": "DE",
                    "signal": "machine_service",
                    "machines_linked": ["CNC spindles", "Industrial electric motors"],
                },
                evidence=SourceEvidence(
                    source_url="https://cnc-service.example.de/about",
                    source_title="Mechatronik GmbH",
                    snippet="Mechatronik GmbH (DE) specializes in repair and maintenance of CNC spindles and industrial electric motors.",
                    domain_type="company",
                ),
            ),
            RawFactClaim(
                category="buyer",
                field_name="buyer",
                value={
                    "company_name": "Gulf Rotating Equipment LLC",
                    "country": "AE",
                    "signal": "related_industry",
                    "machines_linked": [],
                },
                evidence=SourceEvidence(
                    source_url="https://industrial-dist.example.ae/catalog",
                    source_title="Gulf Rotating Equipment",
                    snippet="Gulf Rotating Equipment LLC (AE) operates in industrial machinery distribution.",
                    domain_type="company",
                ),
            ),
            # Intentional unbacked claim (snippet does NOT exist in page) to prove verification gate rejects it
            RawFactClaim(
                category="supplier",
                field_name="supplier",
                value={
                    "supplier_name": "Unverified Phantom Seller",
                    "country": "US",
                    "asking_price": "USD 1.00",
                    "condition": "New",
                    "stock": "9999",
                },
                evidence=SourceEvidence(
                    source_url="https://www.motion.com/products/sku/00123456",
                    source_title="Motion Industries Catalog",
                    snippet="Unverified Phantom Seller sells this for USD 1.00",
                    domain_type="supplier",
                ),
            ),
        ]
        return claims, pages

    def _fixture_dell_0x79h3(
        self, countries: set[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        pages = {
            "https://www.dell.com/support/manuals/poweredge-r740": (
                "Dell PowerEdge R740 System Board / Motherboard Part 0X79H3 (X79H3). "
                "Manufacturer: Dell Technologies, Country: US, Website: https://www.dell.com. "
                "Used in Dell PowerEdge R740 and R740xd rack servers. Status: End of Life (Refurbished market)."
            ),
            "https://www.serversupply.com/DELL-0X79H3": (
                "ServerSupply (US) - Dell 0X79H3 System Board. Asking price: USD 425.00. "
                "Condition: Refurbished. Stock: 12 in stock. Matching numbers: X79H3, 0X79H3, CN-0X79H3. "
                "Note: New OEM stock still in limited production."
            ),
            "https://datacenter-ops.example.uk/infrastructure": (
                "Thames Cloud Hosting Ltd (UK) operates 400+ Dell PowerEdge R740 servers in London data centres."
            ),
        }

        claims = [
            RawFactClaim(
                category="part_detail",
                field_name="product_name",
                value="Dell PowerEdge R740 System Board (0X79H3)",
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Dell PowerEdge R740 System Board / Motherboard Part 0X79H3 (X79H3).",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="part_type",
                value="Server System Board / Motherboard",
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Dell PowerEdge R740 System Board / Motherboard",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="uses",
                value="Dell PowerEdge R740 and R740xd rack servers",
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Used in Dell PowerEdge R740 and R740xd rack servers.",
                    domain_type="manufacturer",
                ),
            ),
            # Conflict example: two sources disagree on in_production
            RawFactClaim(
                category="part_detail",
                field_name="in_production",
                value="No (End of Life)",
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Status: End of Life (Refurbished market).",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="in_production",
                value="Yes (Limited production)",
                evidence=SourceEvidence(
                    source_url="https://www.serversupply.com/DELL-0X79H3",
                    source_title="ServerSupply",
                    snippet="Note: New OEM stock still in limited production.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="matching_number",
                field_name="matching_number",
                value="X79H3",
                evidence=SourceEvidence(
                    source_url="https://www.serversupply.com/DELL-0X79H3",
                    source_title="ServerSupply",
                    snippet="Matching numbers: X79H3, 0X79H3, CN-0X79H3.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="manufacturer",
                field_name="manufacturer",
                value={"name": "Dell Technologies", "country": "US", "website": "https://www.dell.com"},
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Manufacturer: Dell Technologies, Country: US, Website: https://www.dell.com.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="supplier",
                field_name="supplier",
                value={
                    "supplier_name": "ServerSupply",
                    "country": "US",
                    "asking_price": "USD 425.00",
                    "condition": "Refurbished",
                    "stock": "12 in stock",
                },
                evidence=SourceEvidence(
                    source_url="https://www.serversupply.com/DELL-0X79H3",
                    source_title="ServerSupply",
                    snippet="Asking price: USD 425.00. Condition: Refurbished. Stock: 12 in stock.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="machine",
                field_name="machine",
                value="Dell PowerEdge R740 / R740xd",
                evidence=SourceEvidence(
                    source_url="https://www.dell.com/support/manuals/poweredge-r740",
                    source_title="Dell Support Manual",
                    snippet="Used in Dell PowerEdge R740 and R740xd rack servers.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="buyer",
                field_name="buyer",
                value={
                    "company_name": "Thames Cloud Hosting Ltd",
                    "country": "UK",
                    "signal": "machine_service",
                    "machines_linked": ["Dell PowerEdge R740"],
                },
                evidence=SourceEvidence(
                    source_url="https://datacenter-ops.example.uk/infrastructure",
                    source_title="Thames Cloud Hosting",
                    snippet="Thames Cloud Hosting Ltd (UK) operates 400+ Dell PowerEdge R740 servers in London data centres.",
                    domain_type="company",
                ),
            ),
        ]
        return claims, pages

    def _fixture_siemens_plc(
        self, countries: set[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        pages = {
            "https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0": (
                "SIMATIC S7-1200, CPU 1214C, compact CPU, DC/DC/DC. "
                "Manufacturer: Siemens AG, Country: Germany, Website: https://www.siemens.com. "
                "Status: In production. Used in automated packaging lines and factory conveyors."
            ),
            "https://www.radwell.com/Shop?q=6ES7214-1AG40-0XB0": (
                "Radwell International (US) - 6ES7214-1AG40-0XB0. Asking price: USD 589.00. "
                "Condition: New Surplus. Stock: 7 in stock."
            ),
        }
        claims = [
            RawFactClaim(
                category="part_detail",
                field_name="product_name",
                value="SIMATIC S7-1200 CPU 1214C DC/DC/DC",
                evidence=SourceEvidence(
                    source_url="https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0",
                    source_title="Siemens Industry Mall",
                    snippet="SIMATIC S7-1200, CPU 1214C, compact CPU, DC/DC/DC.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="part_type",
                value="Programmable Logic Controller (PLC)",
                evidence=SourceEvidence(
                    source_url="https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0",
                    source_title="Siemens Industry Mall",
                    snippet="SIMATIC S7-1200, CPU 1214C, compact CPU",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="part_detail",
                field_name="in_production",
                value="Yes",
                evidence=SourceEvidence(
                    source_url="https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0",
                    source_title="Siemens Industry Mall",
                    snippet="Status: In production.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="manufacturer",
                field_name="manufacturer",
                value={"name": "Siemens AG", "country": "Germany", "website": "https://www.siemens.com"},
                evidence=SourceEvidence(
                    source_url="https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0",
                    source_title="Siemens Industry Mall",
                    snippet="Manufacturer: Siemens AG, Country: Germany, Website: https://www.siemens.com.",
                    domain_type="manufacturer",
                ),
            ),
            RawFactClaim(
                category="supplier",
                field_name="supplier",
                value={
                    "supplier_name": "Radwell International",
                    "country": "US",
                    "asking_price": "USD 589.00",
                    "condition": "New Surplus",
                    "stock": "7 in stock",
                },
                evidence=SourceEvidence(
                    source_url="https://www.radwell.com/Shop?q=6ES7214-1AG40-0XB0",
                    source_title="Radwell International",
                    snippet="Asking price: USD 589.00. Condition: New Surplus. Stock: 7 in stock.",
                    domain_type="supplier",
                ),
            ),
            RawFactClaim(
                category="machine",
                field_name="machine",
                value="Automated packaging lines and factory conveyors",
                evidence=SourceEvidence(
                    source_url="https://mall.industry.siemens.com/mall/en/ww/Catalog/Product/6ES7214-1AG40-0XB0",
                    source_title="Siemens Industry Mall",
                    snippet="Used in automated packaging lines and factory conveyors.",
                    domain_type="manufacturer",
                ),
            ),
        ]
        return claims, pages

    def _fixture_generic(
        self, part: PartInput, countries: set[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        # M1: Never invent a fake verified catalog.example.com listing for unknown parts
        return [], {}


class LiveResearchProvider(ResearchProvider):
    """
    Live public-web research provider using httpx + BeautifulSoup.
    Searches DuckDuckGo HTML for public manufacturer/supplier/demand pages and
    optionally uses Gemini (google-genai) if GEMINI_API_KEY is configured.
    """

    name = "live"

    _searxng_down_until: float = 0.0
    _firecrawl_down_until: float = 0.0

    def __init__(self, timeout: float = 5.0, max_pages: int = 15) -> None:
        self.timeout = timeout
        self.max_pages = max_pages
        self._gemini_down = False

    def research_part(
        self, part: PartInput, countries: list[str]
    ) -> tuple[list[RawFactClaim], dict[str, str]]:
        base_query = build_safe_query(part)
        pn = part.part_number.strip()
        desc = part.description.strip()
        open_spec = build_open_spec_query(desc)
        # Product-agnostic understanding + localized multi-country query plan (zero HPE/Dell hardcoding)
        self._last_dynamic_product = None
        self._raw_html_cache: dict[str, str] = {}
        self._learned_brand_domains: dict[str, str] = {}
        understanding = understand_product(pn, desc)
        saved_brand_dom = None
        brand_dom_map = getattr(self, "brand_domains", None) or {}
        if understanding.brand:
            saved_brand_dom = brand_dom_map.get(understanding.brand.lower())
        loc_queries = plan_localized_queries(
            pn,
            desc,
            understanding,
            countries or ["US"],
            official_domain=saved_brand_dom,
        )
        queries = [lq.query for lq in loc_queries]
        if base_query not in queries:
            queries.insert(0, base_query)
        if open_spec and len(open_spec) >= 6:
            spec_q = f"{open_spec} {get_locale((countries or ['US'])[0]).price_term}"
            if spec_q not in queries:
                queries.append(spec_q)
        queries = queries[:8]
        pages: dict[str, str] = {}
        claims: list[RawFactClaim] = []
        serper_snippets: dict[str, tuple[str, str]] = {}
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        }
        self._serper_cache: dict[str, tuple[str, str]] = {}
        self._fetched_at_map: dict[str, str] = {}
        self._jsonld_cache: dict[str, dict[str, Any]] = {}
        self._target_countries = [c.strip().lower() for c in (countries or ["us"]) if c.strip()][:4] or ["us"]
        for q in queries:
            assert_no_sensitive_leak(q, part.sensitive)
        urls: list[str] = []
        with ThreadPoolExecutor(max_workers=min(5, len(queries))) as search_pool:
            for found_urls in search_pool.map(self._search_duckduckgo, queries):
                for u in found_urls:
                    if u not in urls:
                        urls.append(u)
        if os.environ.get("BRAVE_API_KEY", "").strip():
            try:
                pd_hits = parallel_discover(build_multi_queries(pn, desc), max_results=12)
                for hit in pd_hits:
                    if hit.url and hit.url not in urls:
                        urls.append(hit.url)
                    if hit.url and hit.url not in self._serper_cache:
                        self._serper_cache[hit.url] = (hit.title, hit.snippet)
            except Exception:
                pass
        serper_snippets = dict(self._serper_cache)

        # Sort URLs by authority tier first so OEM & authorized distributors are always checked first
        authority_rank = {
            SourceAuthority.OFFICIAL_OEM: 0,
            SourceAuthority.AUTHORIZED_DISTRIBUTOR: 1,
            SourceAuthority.RESELLER: 2,
            SourceAuthority.MARKETPLACE: 3,
            SourceAuthority.PUBLIC: 4,
        }
        skip_domains = ("youtube.com", "youtu.be", "facebook.com", "instagram.com", "tiktok.com")
        ordered_urls = sorted(
            [u for u in urls if not any(d in u.lower() for d in skip_domains)],
            key=lambda u: (authority_rank.get(classify_source_authority(u)[0], 4), u),
        )
        ordered_urls.extend(u for u in urls if u not in ordered_urls)

        fetch_notes: list[str] = []
        fc_budget = [0]

        def _try_firecrawl(target_url: str, fallback_title: str) -> tuple[str, str, str] | None:
            if time.monotonic() < LiveResearchProvider._firecrawl_down_until:
                return None
            if fc_budget[0] >= 3:
                return None
            fc_client = FirecrawlClient(timeout=10.0, max_retries=1)
            if not fc_client.configured:
                return None
            fc_budget[0] += 1
            fr = fc_client.scrape(target_url, formats=("markdown",), max_chars=15000)
            if not fr.success and ("ConnectError" in fr.error or "10061" in fr.error):
                LiveResearchProvider._firecrawl_down_until = time.monotonic() + 60.0
                return None
            if fr.success and len(fr.markdown) >= 120:
                self._fetched_at_map[target_url] = fr.fetched_at
                ftitle = fr.title or fallback_title
                return (target_url, ftitle, f"{ftitle}. {fr.markdown}")
            return None

        def _fetch_one(target_url: str) -> tuple[str, str, str] | None:
            try:
                with httpx.Client(verify=_SSL_CTX, timeout=self.timeout, follow_redirects=True, headers=headers) as c:
                    resp = c.get(target_url)
                ctype = resp.headers.get("content-type", "")
                if resp.status_code != 200 or "text/html" not in ctype:
                    if resp.status_code in (403, 429, 503):
                        fc_res = _try_firecrawl(target_url, target_url)
                        if fc_res is not None:
                            return fc_res
                    fetch_notes.append(f"{resp.status_code}")
                    return None
                self._raw_html_cache[target_url] = resp.text
                jsonld = extract_jsonld_product(resp.text)
                if jsonld:
                    self._jsonld_cache[target_url] = jsonld
                soup = BeautifulSoup(resp.text, "html.parser")
                title = (soup.title.string or "").strip() if soup.title else target_url
                meta_desc_tag = soup.find("meta", attrs={"name": "description"})
                meta_desc = (meta_desc_tag.get("content", "") or "").strip() if meta_desc_tag else ""
                body_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:15000]
                if len(body_text) < 120:
                    fc_res = _try_firecrawl(target_url, title)
                    if fc_res is not None:
                        return fc_res
                    return None
                self._fetched_at_map[target_url] = utc_now_iso()
                return (target_url, title, f"{title}. {meta_desc}. {body_text}".strip())
            except Exception as exc:
                fetch_notes.append(type(exc).__name__)
                return None

        # Keep domain diversity across the whole internet (max 2 URLs per domain, up to 10 total)
        diverse_urls: list[str] = []
        domain_counts: dict[str, int] = {}
        for u in ordered_urls:
            dom = urlparse(u).netloc.lower().replace("www.", "")
            if domain_counts.get(dom, 0) >= 2:
                continue
            domain_counts[dom] = domain_counts.get(dom, 0) + 1
            diverse_urls.append(u)
            if len(diverse_urls) >= 15:
                break
        candidates = diverse_urls or ordered_urls[:8]
        fetched_docs: list[tuple[str, str, str]] = []
        if candidates:
            with ThreadPoolExecutor(max_workers=min(12, len(candidates))) as pool:
                futures = [pool.submit(_fetch_one, u) for u in candidates]
                for fut in as_completed(futures):
                    item = fut.result()
                    if item is not None:
                        fetched_docs.append(item)
                        if len(fetched_docs) >= self.max_pages:
                            break

        page_docs_for_ai: list[tuple[str, str, str]] = []
        dyn_verified_facts = []
        dyn_replacements: list[str] = []
        dyn_brand: Optional[str] = understanding.brand
        dyn_cat: Optional[str] = understanding.category if understanding.category != "Unknown" else None
        dyn_official_dom: Optional[str] = saved_brand_dom
        for url, title, text in fetched_docs[: self.max_pages]:
            pages[url] = text
            claims.extend(self._extract_deterministic(part.part_number, url, title, text, description=part.description))
            page_docs_for_ai.append((url, title, text[:2500]))
            raw_html = self._raw_html_cache.get(url, "")
            ts_fetched = self._fetched_at_map.get(url, utc_now_iso())
            j_brand, j_cat, j_facts = extract_jsonld_facts(raw_html, part.part_number, url, ts_fetched)
            if j_brand and not dyn_brand:
                dyn_brand = j_brand
            if j_cat and not dyn_cat:
                dyn_cat = j_cat
            if (j_brand or dyn_brand) and not dyn_official_dom and is_official_brand_domain(j_brand or dyn_brand, url):
                dyn_official_dom = _registrable_domain(url)
                self._learned_brand_domains[(j_brand or dyn_brand).lower()] = dyn_official_dom
            t_facts = extract_html_spec_pairs(raw_html, part.part_number, url, ts_fetched)
            for df in j_facts + t_facts:
                checked = verify_fact(df, part.part_number, text)
                if checked.verified:
                    dyn_verified_facts.append(checked)
        for c in claims:
            if c.category == "matching_number" and isinstance(c.value, str):
                ok_r, _ = verify_replacement(c.value, c.evidence.snippet, part.part_number, pages.get(c.evidence.source_url, ""))
                if ok_r and c.value not in dyn_replacements:
                    dyn_replacements.append(c.value)
        fx_info = fetch_daily_rates(allow_network=False)
        self._last_dynamic_product = build_dynamic_product(
            part_number=part.part_number,
            understanding=understanding,
            verified_facts=dyn_verified_facts[:60],
            replacement_numbers=dyn_replacements,
            search_queries=queries,
            countries=[c.upper() for c in (countries or ["US"])],
            rate_date=fx_info.rate_date,
            brand_override=dyn_brand,
            category_override=dyn_cat,
            official_domain=dyn_official_dom,
        )

        # Always extract from Serper's live Google snippets for all remaining URLs
        snippet_docs: list[tuple[str, str, str]] = []
        if serper_snippets:
            for url, (title, snippet) in sorted(serper_snippets.items()):
                if url in pages or any(d in url.lower() for d in skip_domains):
                    continue
                text = f"{title}. {snippet}".strip()
                pages[url] = text
                snippet_docs.append((url, title, text))
                claims.extend(
                    self._extract_deterministic(part.part_number, url, title, text, description=part.description)
                )

        # Single combined Gemini call across fetched pages + Serper snippets (1 call per part max)
        combined_ai_docs = (page_docs_for_ai + snippet_docs)[:15]
        if api_key and combined_ai_docs and not self._gemini_down:
            try:
                ai_batch_claims = self._extract_batch_with_gemini(
                    api_key, part.part_number, combined_ai_docs
                )
                if not ai_batch_claims:
                    # Do not retry failing Gemini repeatedly inside a batch if 429/error tripped
                    pass
                claims.extend(ai_batch_claims)
            except Exception:
                self._gemini_down = True

        if not urls:
            print(
                f"[live-debug] Search engines returned 0 URLs for '{part.part_number}' "
                f"(status: {getattr(self, '_last_search_status', 'unknown')})."
            )
        else:
            note_str = f", fetch_skips={fetch_notes[:6]}" if fetch_notes else ""
            print(
                f"[live-debug] Found {len(urls)} URL(s), fetched {len(pages)} page(s), "
                f"extracted {len(claims)} raw claim(s){note_str}."
            )

        return claims, pages

    def _extract_batch_with_gemini(
        self,
        api_key: str,
        part_number: str,
        docs: list[tuple[str, str, str]],
    ) -> list[RawFactClaim]:
        """Single batched Gemini call over Serper snippets to extract structured verified facts."""
        try:
            import json
            from google import genai

            client = genai.Client(api_key=api_key, http_options={'timeout': 12000})
            joined = "\n\n".join(
                f"[SOURCE {i}] URL: {url}\nTitle: {title}\nText: {text}"
                for i, (url, title, text) in enumerate(docs, start=1)
            )
            prompt = (
                f"You are extracting structured hardware intelligence for part '{part_number}' ONLY from the sources below.\n"
                "Return ONLY a JSON array of objects with keys: source_url, category, field_name, value, snippet.\n"
                "Rules:\n"
                "- Valid categories & field_names:\n"
                "  * part_detail: product_name, part_type, specifications, uses, in_production\n"
                "  * matching_number: matching_number (string, e.g. 838087-B21, 840760-191)\n"
                "  * compatible_manufacturer: compatible_manufacturer (string, e.g. AddOn, Integral)\n"
                "  * manufacturer: manufacturer (object {name, country, website})\n"
                "  * machine: machine (string, e.g. HPE ProLiant DL385 Gen10)\n"
                "  * supplier: supplier (object {supplier_name, country, asking_price, condition, stock})\n"
                "  * buyer: buyer (object {company_name, country, signal, machines_linked}) ONLY if source proves a buyer/dealer with contact.\n"
                "- 'source_url' MUST match one of the exact URLs above.\n"
                "- 'snippet' MUST be an exact verbatim substring from that source's Text.\n"
                "- Never invent or guess facts not in the Text.\n\n"
                f"{joined[:14000]}"
            )
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
            )
            raw = (resp.text or "").strip()
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                return []
            items = json.loads(match.group(0))
            url_title_map = {url: title for url, title, _ in docs}
            claims: list[RawFactClaim] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                s_url = str(item.get("source_url", "")).strip()
                snippet = str(item.get("snippet", "")).strip()
                if not s_url or not snippet or s_url not in url_title_map:
                    continue
                authority, root_domain = classify_source_authority(s_url)
                claims.append(
                    RawFactClaim(
                        category=str(item.get("category", "part_detail")),
                        field_name=str(item.get("field_name", "product_name")),
                        value=item.get("value", ""),
                        evidence=SourceEvidence(
                            source_url=s_url,
                            source_title=url_title_map[s_url],
                            snippet=snippet,
                            fetched_at=getattr(self, "_fetched_at_map", {}).get(s_url, utc_now_iso()),
                            domain_type="public",
                            authority_tier=authority,
                            source_domain=root_domain,
                        ),
                    )
                )
            print(f"[live-debug] Gemini AI extracted {len(claims)} claim(s) from snippets.")
            return claims
        except Exception as exc:
            print(f"[live-debug] Gemini batch extraction skipped ({type(exc).__name__}): {str(exc)[:120]}")
            if "429" in str(exc) or "404" in str(exc) or "403" in str(exc):
                self._gemini_down = True
            return []

    def _extract_with_gemini(
        self, api_key: str, part_number: str, url: str, title: str, text: str
    ) -> list[RawFactClaim]:
        """Extract structured claims with verbatim snippets using google-genai."""
        try:
            import json
            from google import genai

            client = genai.Client(api_key=api_key, http_options={'timeout': 12000})
            prompt = (
                f"Extract verified facts ONLY from the page text below for part '{part_number}'.\n"
                "Return a JSON array of objects with keys: category, field_name, value, snippet.\n"
                "Valid categories: part_detail, matching_number, manufacturer, supplier, machine, buyer, alternative.\n"
                "For every item, 'snippet' MUST be an exact verbatim substring from the page text.\n"
                "If a fact is not in the text, omit it. Do NOT guess.\n\n"
                f"Page URL: {url}\nPage Title: {title}\nPage Text:\n{text[:8000]}"
            )
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
            )
            raw = (resp.text or "").strip()
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                return self._extract_deterministic(part_number, url, title, text)
            items = json.loads(match.group(0))
            claims: list[RawFactClaim] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                snippet = str(item.get("snippet", "")).strip()
                if not snippet:
                    continue
                claims.append(
                    RawFactClaim(
                        category=str(item.get("category", "part_detail")),
                        field_name=str(item.get("field_name", "product_name")),
                        value=item.get("value", ""),
                        evidence=SourceEvidence(
                            source_url=url,
                            source_title=title,
                            snippet=snippet,
                            domain_type="public",
                        ),
                    )
                )
            return claims or self._extract_deterministic(part_number, url, title, text)
        except Exception:
            return self._extract_deterministic(part_number, url, title, text)

    def _extract_ddg_url(self, href: str) -> str | None:
        if not href:
            return None
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/l/?" in href:
            qs = parse_qs(urlparse(href).query)
            uddg = qs.get("uddg", [])
            return unquote(uddg[0]) if uddg else None
        if href.startswith("http"):
            return href
        return None

    def _search_google_serper(self, query: str, api_key: str, gl: str = "us", hl: str = "en") -> list[str]:
        for attempt in range(2):
            try:
                with httpx.Client(verify=_SSL_CTX, timeout=max(10.0, self.timeout)) as client:
                    resp = client.post(
                        "https://google.serper.dev/search",
                        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                        json={"q": query, "gl": gl, "hl": hl, "num": 15},
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    links: list[str] = []
                    cache = getattr(self, "_serper_cache", None)
                    for item in data.get("organic", []):
                        if isinstance(item, dict) and item.get("link"):
                            link = item["link"]
                            links.append(link)
                            if isinstance(cache, dict):
                                snip = str(item.get("snippet", ""))
                                price_info = item.get("price") or item.get("priceRange")
                                if price_info and str(price_info) not in snip:
                                    snip = f"{snip} Price: {price_info}".strip()
                                cache[link] = (
                                    str(item.get("title", "")),
                                    snip,
                                )
                    return links
            except Exception:
                if attempt == 0:
                    import time
                    time.sleep(0.5)
        return []

    def _search_google_cse(self, query: str, api_key: str, cse_id: str) -> list[str]:
        try:
            with httpx.Client(verify=_SSL_CTX, timeout=self.timeout) as client:
                resp = client.get(
                    "https://www.googleapis.com/customsearch/v1",
                    params={"key": api_key, "cx": cse_id, "q": query, "num": 10},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    return [
                        item["link"]
                        for item in data.get("items", [])
                        if isinstance(item, dict) and item.get("link")
                    ]
        except Exception:
            pass
        return []

    def _search_google_gemini_grounding(self, query: str, api_key: str) -> list[str]:
        """Use Gemini's built-in Google Search grounding to get live Google URLs."""
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key, http_options={'timeout': 12000})
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=f"Search Google for: {query}",
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]
                ),
            )
            urls: list[str] = []
            for cand in resp.candidates or []:
                gm = getattr(cand, "grounding_metadata", None)
                if not gm:
                    continue
                for chunk in getattr(gm, "grounding_chunks", []) or []:
                    web = getattr(chunk, "web", None)
                    uri = getattr(web, "uri", None) if web else None
                    if uri and uri.startswith("http") and uri not in urls:
                        urls.append(uri)
            return urls
        except Exception:
            return []

    def _search_duckduckgo(self, query: str) -> list[str]:
        merged: list[str] = []
        statuses: list[str] = []
        searx_url = os.environ.get("SEARXNG_URL", "").strip()
        if searx_url and time.monotonic() >= LiveResearchProvider._searxng_down_until:
            sx_client = SearXNGClient(base_url=searx_url, timeout=5.0, max_retries=1)
            sx_lang = get_locale((getattr(self, "_target_countries", ["us"]) or ["us"])[0]).hl
            sx_hits = sx_client.search(query, count=12, language=sx_lang)
            if sx_hits:
                cache = getattr(self, "_serper_cache", None)
                ts_map = getattr(self, "_fetched_at_map", None)
                for h in sx_hits:
                    if h.url not in merged:
                        merged.append(h.url)
                    if isinstance(cache, dict) and h.url not in cache:
                        cache[h.url] = (h.title, h.snippet)
                    if isinstance(ts_map, dict) and h.url not in ts_map:
                        ts_map[h.url] = h.fetched_at
                statuses.append(f"searxng={len(sx_hits)}")
            else:
                # Quick connectivity check so offline SearXNG is skipped cleanly for 60s
                hc = sx_client.health_check(timeout=1.0)
                if not hc.get("healthy"):
                    LiveResearchProvider._searxng_down_until = time.monotonic() + 60.0

        serper_key = os.environ.get("SERPER_API_KEY")
        if serper_key:
            sel = getattr(self, "_target_countries", ["us"])
            locales_to_hit = []
            seen_gl: set[str] = set()
            for c in sel[:4]:
                loc = get_locale(c)
                if loc.gl not in seen_gl:
                    seen_gl.add(loc.gl)
                    locales_to_hit.append(loc)
            if not locales_to_hit:
                locales_to_hit = [get_locale("US")]
            for loc in locales_to_hit:
                s_urls = self._search_google_serper(query, serper_key, gl=loc.gl, hl=loc.hl)
                if s_urls:
                    for u in s_urls:
                        if u not in merged:
                            merged.append(u)
                    statuses.append(f"serper_{loc.gl}_{loc.hl}={len(s_urls)}")
                if len(merged) >= 28:
                    break

        if merged:
            self._last_search_status = ", ".join(statuses)
            return merged

        cse_key = os.environ.get("GOOGLE_CSE_API_KEY")
        cse_id = os.environ.get("GOOGLE_CSE_ID")
        if cse_key and cse_id:
            urls = self._search_google_cse(query, cse_key, cse_id)
            if urls:
                self._last_search_status = "google_cse=200"
                return urls

        gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if gemini_key:
            urls = self._search_google_gemini_grounding(query, gemini_key)
            if urls:
                self._last_search_status = "google_gemini_grounding=200"
                return urls

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
        urls: list[str] = []
        statuses: list[str] = []
        try:
            with httpx.Client(verify=_SSL_CTX, timeout=self.timeout, follow_redirects=True, headers=headers) as client:
                resp = client.get(f"https://html.duckduckgo.com/html/?q={quote_plus(query)}")
                statuses.append(f"ddg={resp.status_code}")
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    for a in soup.select("a.result__a"):
                        resolved = self._extract_ddg_url(a.get("href", ""))
                        if resolved and resolved not in urls:
                            urls.append(resolved)

                if not urls:
                    bing = client.get(f"https://www.bing.com/search?q={quote_plus(query)}")
                    statuses.append(f"bing={bing.status_code}")
                    if bing.status_code == 200:
                        b_soup = BeautifulSoup(bing.text, "lxml")
                        for a in b_soup.select("li.b_algo h2 a"):
                            href = a.get("href", "")
                            if href.startswith("http") and href not in urls:
                                urls.append(href)
        except Exception as exc:
            statuses.append(f"err={type(exc).__name__}")
        self._last_search_status = ", ".join(statuses)
        return urls

    def _find_part_match(self, part_number: str, text: str) -> re.Match[str] | None:
        """Strict boundary-preserving exact part match (P36649-001 != P36649-001-02)."""
        pn = (part_number or "").strip()
        if not pn or not text or not exact_part_number_match(pn, text):
            return None
        pattern = re.compile(rf"(?<![A-Za-z0-9\-/]){re.escape(pn)}(?![A-Za-z0-9\-/])", re.IGNORECASE)
        return pattern.search(text)

    @staticmethod
    def _extract_spec_tokens(description: str) -> list[str]:
        low = (description or "").lower()
        toks = re.findall(r"\b(?:\d+(?:\.\d+)?(?:tb|gb|mb|mhz|ghz|w|v)|nvme|sata|sas|pcie|ssd|hdd|ddr[345]|rdimm|udimm|lrdimm|sff|lff|bearing|valve|sensor|motor|plc|relay|psu)\b", low)
        return list(dict.fromkeys(toks))

    @staticmethod
    def _is_title_relevant(description: str, title: str, text: str) -> bool:
        desc_tokens = LiveResearchProvider._extract_spec_tokens(description)
        if not desc_tokens:
            return True
        hay = f"{title} {text[:350]}".lower()
        # Reject glaringly unrelated collisions like "Hewlett Packard Hose" for an SSD
        if any(bad in title.lower() for bad in ("hose", "gasket", "shirt", "apparel", "toy")) and not any(t in hay for t in desc_tokens):
            return False
        matched = sum(1 for t in desc_tokens if t in hay)
        return matched >= 1

    def _extract_deterministic(
        self, part_number: str, url: str, title: str, text: str, description: str = ""
    ) -> list[RawFactClaim]:
        claims: list[RawFactClaim] = []
        authority, root_domain = classify_source_authority(url)
        known_oems_all = {
            "Hewlett Packard Enterprise": ("Hewlett Packard Enterprise (HPE)", "US", "https://www.hpe.com"),
            "HPE": ("Hewlett Packard Enterprise (HPE)", "US", "https://www.hpe.com"),
            "Dell": ("Dell Technologies", "US", "https://www.dell.com"),
            "Lenovo": ("Lenovo", "China/US", "https://www.lenovo.com"),
            "Samsung": ("Samsung Electronics", "South Korea", "https://www.samsung.com"),
            "Micron": ("Micron Technology", "US", "https://www.micron.com"),
            "Intel": ("Intel Corporation", "US", "https://www.intel.com"),
            "Solidigm": ("Solidigm", "US", "https://www.solidigm.com"),
            "Kioxia": ("Kioxia Corporation", "Japan", "https://www.kioxia.com"),
            "Seagate": ("Seagate Technology", "US", "https://www.seagate.com"),
            "Western Digital": ("Western Digital", "US", "https://www.westerndigital.com"),
            "Toshiba": ("Toshiba", "Japan", "https://www.toshiba.com"),
            "Kingston": ("Kingston Technology", "US", "https://www.kingston.com"),
            "SK Hynix": ("SK Hynix", "South Korea", "https://www.skhynix.com"),
            "HGST": ("HGST / Western Digital", "US", "https://www.westerndigital.com"),
            "SanDisk": ("SanDisk", "US", "https://www.sandisk.com"),
            "Crucial": ("Crucial / Micron", "US", "https://www.crucial.com"),
            "Transcend": ("Transcend Information", "Taiwan", "https://www.transcend-info.com"),
            "Cisco": ("Cisco Systems", "US", "https://www.cisco.com"),
            "Supermicro": ("Supermicro", "US", "https://www.supermicro.com"),
            "NVIDIA": ("NVIDIA Corporation", "US", "https://www.nvidia.com"),
            "Broadcom": ("Broadcom Inc.", "US", "https://www.broadcom.com"),
            "AMD": ("AMD", "US", "https://www.amd.com"),
            "Fujitsu": ("Fujitsu", "Japan", "https://www.fujitsu.com"),
            "IBM": ("IBM", "US", "https://www.ibm.com"),
            "NetApp": ("NetApp", "US", "https://www.netapp.com"),
            "Siemens": ("Siemens AG", "Germany", "https://www.siemens.com"),
            "SKF": ("SKF Group", "Sweden", "https://www.skf.com"),
            "ABB": ("ABB Ltd", "Switzerland", "https://new.abb.com"),
            "Schneider": ("Schneider Electric", "France", "https://www.se.com"),
            "Allen-Bradley": ("Rockwell Automation", "US", "https://www.rockwellautomation.com"),
            "Omron": ("Omron Corporation", "Japan", "https://www.omron.com"),
            "Festo": ("Festo SE", "Germany", "https://www.festo.com"),
            "Bosch": ("Robert Bosch GmbH", "Germany", "https://www.bosch.com"),
            "Honeywell": ("Honeywell", "US", "https://www.honeywell.com"),
            "Eaton": ("Eaton", "Ireland/US", "https://www.eaton.com"),
            "Keyence": ("Keyence", "Japan", "https://www.keyence.com"),
            "Mitsubishi": ("Mitsubishi Electric", "Japan", "https://www.mitsubishielectric.com"),
            "Danfoss": ("Danfoss", "Denmark", "https://www.danfoss.com"),
            "Panasonic": ("Panasonic", "Japan", "https://www.panasonic.com"),
        }

        pn_match = self._find_part_match(part_number, text)
        if not pn_match:
            # M10: Require matching capacity AND interface (when present in description) for cross-brand equivalents
            spec_toks = self._extract_spec_tokens(description)
            hay = f"{title} {text}".lower()
            exp_cap_m = re.search(r"\b(\d+(?:\.\d+)?\s*(?:tb|gb|mb))\b", (description or "").lower())
            exp_iface_m = re.search(r"\b(nvme|sas|sata)\b", (description or "").lower())
            cap_ok = True
            if exp_cap_m:
                exp_c = re.sub(r"\s+", "", exp_cap_m.group(1))
                found_caps = {re.sub(r"\s+", "", c) for c in re.findall(r"\b(\d+(?:\.\d+)?\s*(?:tb|gb|mb))\b", hay)}
                cap_ok = (exp_c in found_caps)
            iface_ok = True
            if exp_iface_m:
                iface_ok = bool(re.search(rf"\b{exp_iface_m.group(1)}\b", hay))
            matched_specs = [t for t in spec_toks if t in hay]
            if cap_ok and iface_ok and len(spec_toks) >= 2 and len(matched_specs) >= 2:
                alt_prices = find_all_prices(text)
                if alt_prices:
                    ps, pe, num_v, cur_c, raw_p = alt_prices[0]
                    if num_v > 0:
                        alt_jld = getattr(self, "_jsonld_cache", {}).get(url) or {}
                        alt_mfg = str(alt_jld.get("brand") or "").strip() or "Unknown"
                        if alt_mfg == "Unknown":
                            for kw, (oname, _, _) in known_oems_all.items():
                                if re.search(rf"\b{re.escape(kw)}\b", f"{title} {text[:250]}", re.IGNORECASE):
                                    alt_mfg = oname
                                    break
                        alt_title = title.split("|")[0].split(" - ")[0].strip()[:80]
                        p_s = max(0, ps - 35)
                        p_e = min(len(text), pe + 75)
                        dom = urlparse(url).netloc.replace("www.", "")
                        claims.append(
                            RawFactClaim(
                                category="alternative",
                                field_name="alternative",
                                value={
                                    "part_number": alt_title,
                                    "manufacturer": alt_mfg,
                                    "reason": f"Equivalent spec match ({', '.join(matched_specs[:4])}) — {raw_p} at {dom}",
                                },
                                evidence=SourceEvidence(
                                    source_url=url,
                                    source_title=title,
                                    snippet=text[p_s:p_e].strip(),
                                    fetched_at=getattr(self, "_fetched_at_map", {}).get(url, utc_now_iso()),
                                    domain_type="public",
                                    authority_tier=authority,
                                    source_domain=root_domain,
                                ),
                            )
                        )
            return claims

        if description and not self._is_title_relevant(description, title, text):
            # Ignore obvious part-number collisions like "Hewlett Packard Hose" for an SSD
            return claims

        pn_idx = pn_match.start()
        start = max(0, pn_idx - 60)
        end = min(len(text), pn_idx + 200)
        snippet = text[start:end].strip()
        authority, root_domain = classify_source_authority(url)

        def _ev(dtype: str = "public", snip: str = snippet) -> SourceEvidence:
            return SourceEvidence(
                source_url=url,
                source_title=title,
                snippet=snip,
                fetched_at=getattr(self, "_fetched_at_map", {}).get(url, utc_now_iso()),
                domain_type=dtype,
                authority_tier=authority,
                source_domain=root_domain,
            )

        clean_title = title.split("|")[0].split(" - ")[0].strip()[:120]
        # Only emit product_name if it adds real descriptive text beyond the bare part number
        is_bare_pn = re.sub(r"[^A-Za-z0-9]", "", clean_title).lower() == re.sub(
            r"[^A-Za-z0-9]", "", part_number
        ).lower()
        if clean_title and not is_bare_pn and (not description or self._is_title_relevant(description, clean_title, snippet)):
            claims.append(
                RawFactClaim(
                    category="part_detail",
                    field_name="product_name",
                    value=clean_title,
                    evidence=_ev("public", snippet),
                )
            )

        # Detect part type (avoid UI words like bare "Switch")
        type_match = re.search(
            r"\b(Programmable Logic Controller|PLC|CPU|Deep Groove Ball Bearing|Ball Bearing|Bearing|"
            r"System Board|Motherboard|Power Supply|Controller|Sensor|Valve|Pump|Motor|"
            r"Ethernet Switch|Limit Switch|Inverter|Servo Drive|Drive|Module|Relay)\b",
            text,
            re.IGNORECASE,
        )
        if type_match:
            t_start = max(0, type_match.start() - 30)
            t_end = min(len(text), type_match.end() + 50)
            claims.append(
                RawFactClaim(
                    category="part_detail",
                    field_name="part_type",
                    value=type_match.group(1),
                    evidence=_ev("public", text[t_start:t_end].strip()),
                )
            )

        # Detect technical specifications (industrial + IT/server/storage)
        spec_match = re.search(
            r"([^.]{0,60}\b(?:\d+(?:\.\d+)?\s?(?:V|VDC|VAC|A|W|kW|mm|cm|KB|MB|GB|TB|DI|DO|AI|Hz|GHz|Gbps|RPM)|"
            r"IP\d{2}|PROFINET|Modbus|NVMe|SAS|SATA|PCIe|DDR[45]|SFF|LFF|U\.[23]|2\.5\"?|3\.5\"?)\b[^.]{0,80})",
            text,
            re.IGNORECASE,
        )
        if spec_match:
            spec_snip = spec_match.group(1).strip()
            claims.append(
                RawFactClaim(
                    category="part_detail",
                    field_name="specifications",
                    value=spec_snip[:160],
                    evidence=_ev("public", spec_snip),
                )
            )

        # M10: Detect lifecycle / production status with negation awareness ('never discontinued', 'not obsolete')
        prod_match = re.search(
            r"\b(in production|active product|discontinued|end of life|obsolete|phase[- ]?out)\b",
            text,
            re.IGNORECASE,
        )
        if prod_match:
            p_s = max(0, prod_match.start() - 30)
            p_e = min(len(text), prod_match.end() + 40)
            prefix_low = text[max(0, prod_match.start() - 18) : prod_match.start()].lower()
            is_negated = bool(re.search(r"\b(not|never|no longer|n't)\s+$", prefix_low))
            status_word = prod_match.group(1)
            is_eol = any(w in status_word.lower() for w in ("discontinued", "end", "obsolete", "phase"))
            if is_negated:
                is_eol = not is_eol
            val = "No (Discontinued / End of Life)" if is_eol else "Yes (Active)"
            claims.append(
                RawFactClaim(
                    category="part_detail",
                    field_name="in_production",
                    value=val,
                    evidence=_ev("public", text[p_s:p_e].strip()),
                )
            )

        # Strip customer review/comment sections so review mentions never become matching numbers
        main_text_for_alts = re.split(
            r"\b(?:customer\s+reviews?|buyer\s+reviews?|verified\s+purchase|q&a|user\s+comments?)\b",
            text,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        alt_patterns = [
            # Universal replacement / cross-reference patterns across EN, DE, FR, ES, IT, JA, ZH (no HPE suffix assumptions)
            re.compile(
                r"(?:replaces|replacement\s+for|equivalent(?:\s+to)?|alternative|cross[- ]?ref(?:erence)?|"
                r"option\s+(?:part\s+)?(?:no\.?|number)|option\s+part|supersedes|superseded\s+by|"
                r"ersatz\s+für|ersetzt|remplace|sostituisce|reemplaza|代替|互換)[:\s#]+([A-Z0-9][A-Z0-9\-/]{3,22})",
                re.IGNORECASE,
            ),
        ]
        seen_alts: set[str] = set()
        _reseller_suffix_re = re.compile(
            r"-(?:0\d|FS|BN|AM|AX|IG|CR|RF|REF|PULL|NEW|OS|BULK|RW|OE|OEM|RC|NOB|OB|US|EU)$",
            re.IGNORECASE,
        )
        _exp_cap_m = re.search(r"\b(\d+(?:\.\d+)?)\s*(tb|gb)\b", description.lower())
        _exp_cap = f"{_exp_cap_m.group(1)}{_exp_cap_m.group(2)}" if _exp_cap_m else None
        _exp_type = "ssd" if "ssd" in description.lower() else ("hdd" if re.search(r"\b(hdd|7\.2k|10k|15k)\b", description.lower()) else None)

        def _is_valid_pn_token(tok: str) -> bool:
            if len(tok) < 5 or len(tok) > 22:
                return False
            if not re.search(r"\d", tok):  # real part numbers contain digits (kills ZAHLUNGSM, BROWSER, PRODUCTS)
                return False
            if re.fullmatch(r"\d{12,14}", tok):  # skip EAN/UPC barcodes like 0735858421232
                return False
            pn_up = part_number.strip().upper()
            if tok == pn_up:
                return False
            # Reject third-party / reseller suffix variants (e.g. P20798-001-02, P20798-001-FS, MMRR9-BN)
            if tok.startswith(pn_up + "-") or _reseller_suffix_re.search(tok):
                return False
            return True

        for pat in alt_patterns:
            for m_alt in pat.finditer(main_text_for_alts):
                alt_pn = m_alt.group(1).strip().upper().strip("-.")
                if not _is_valid_pn_token(alt_pn) or alt_pn in seen_alts:
                    continue
                a_s = max(0, m_alt.start() - 35)
                a_e = min(len(text), m_alt.end() + 55)
                alt_snip = text[a_s:a_e].strip()
                clause_left = max(0, text.rfind(".", max(0, m_alt.start() - 60), m_alt.start()) + 1)
                clause_right_dot = text.find(".", m_alt.end(), min(len(text), m_alt.end() + 70))
                clause_right = clause_right_dot if clause_right_dot != -1 else min(len(text), m_alt.end() + 70)
                clause_low = text[clause_left:clause_right].lower()
                # Reject cross-product mismatches in same clause (e.g. 6TB HDD 782995-001 for a 1.92TB NVMe SSD)
                if _exp_type == "ssd" and re.search(r"\b(hdd|hard\s+drive|7200\s*rpm|10k\s*rpm|15k\s*rpm)\b", clause_low):
                    continue
                if _exp_cap:
                    snip_cap_m = re.search(r"\b(\d+(?:\.\d+)?)\s*(tb|gb)\b", clause_low)
                    if snip_cap_m and f"{snip_cap_m.group(1)}{snip_cap_m.group(2)}" != _exp_cap:
                        continue
                seen_alts.add(alt_pn)
                claims.append(
                    RawFactClaim(
                        category="matching_number",
                        field_name="matching_number",
                        value=alt_pn,
                        evidence=_ev("public", alt_snip),
                    )
                )
                if len(seen_alts) >= 4:
                    break
            if len(seen_alts) >= 4:
                break

        # Detect specific machine / server models where the part is used
        machine_models = re.findall(
            r"\b((?:HPE\s+)?ProLiant\s+(?:DL|ML|BL|SY)\s?\d{3,4}[a-z]?(?:\s+Gen\d+)?|"
            r"(?:HPE\s+)?(?:Apollo|Synergy|StoreEasy)\s?[A-Z0-9\-]*|"
            r"(?:HP\s+)?Z\d\s+G\d(?:\s+workstation)?|"
            r"(?:Dell\s+)?PowerEdge\s+[RTMC]\d{3,4}[a-z]*|"
            r"SIMATIC\s+S7-\d{3,4}|"
            r"ThinkSystem\s+S[RT]\d{3}|"
            r"Cisco\s+UCS\s+[A-Z0-9\-]+)\b",
            text,
            re.IGNORECASE,
        )
        seen_mod_keys: set[str] = set()
        for mod in dict.fromkeys(m.strip() for m in machine_models):
            clean_mod = re.sub(r"\s+server$", "", mod.strip(), flags=re.IGNORECASE)
            mod_key = re.sub(r"\s+", " ", clean_mod.lower())
            if mod_key in seen_mod_keys or len(clean_mod) < 5:
                continue
            seen_mod_keys.add(mod_key)
            m_mod = re.search(re.escape(mod), text, re.IGNORECASE)
            if m_mod:
                ms = max(0, m_mod.start() - 25)
                me = min(len(text), m_mod.end() + 45)
                claims.append(
                    RawFactClaim(
                        category="machine",
                        field_name="machine",
                        value=clean_mod,
                        evidence=_ev("public", text[ms:me].strip()),
                    )
                )

        # Detect uses / compatibility — reject marketing fluff and mid-word cut-off fragments
        use_match = re.search(
            r"(?:^|[.!?;]\s+)([A-Z][^.!?]{8,140}\b(?:compatible with|used in|for use with|designed for|"
            r"ProLiant|PowerEdge|Apollo|Synergy|StoreEasy|3PAR|ThinkSystem|SIMATIC|Cisco UCS)\b[^.!?]{0,80})",
            text,
        )
        if use_match:
            u_snip = use_match.group(1).strip()
            u_low = u_snip.lower()
            _ad_noise = (
                "shop ", " | ", "cart", "wishlist", "add to", "free shipping", "buy now",
                "specifically crafted", "seamless compatibility", "reliable integration",
                "established hardware", "star", "rating", "review", "⭐", "best price",
            )
            if not any(noise in u_low for noise in _ad_noise) and not u_snip[0].islower():
                claims.append(
                    RawFactClaim(
                        category="part_detail",
                        field_name="uses",
                        value=u_snip[:160],
                        evidence=_ev("public", u_snip),
                    )
                )

        # Load schema.org/Product JSON-LD first so ANY brand/price works dynamically (zero hardcoding required)
        jld = getattr(self, "_jsonld_cache", {}).get(url) or {}
        jld_matches_pn = bool(
            jld
            and (
                exact_part_number_match(part_number, str(jld.get("mpn", "")))
                or exact_part_number_match(part_number, str(jld.get("sku", "")))
                or exact_part_number_match(part_number, str(jld.get("name", "")))
            )
        )
        oem_window_start = max(0, pn_idx - 120)
        oem_window_end = min(len(text), pn_idx + 120)
        oem_scope = f"{title} {text[oem_window_start:oem_window_end]}"
        oem_emitted = False
        jld_brand = str(jld.get("brand") or "").strip() if jld_matches_pn else ""
        if jld_brand and len(jld_brand) >= 2:
            m_jb = re.search(rf"\b{re.escape(jld_brand)}\b", text, re.IGNORECASE)
            if m_jb:
                o_start = max(0, m_jb.start() - 40)
                o_end = min(len(text), m_jb.end() + 80)
                matched_site = "Not found"
                matched_country = "Not found"
                for kw, (_, o_country, o_site) in known_oems_all.items():
                    if kw.lower() in jld_brand.lower() or jld_brand.lower() in kw.lower():
                        matched_country, matched_site = o_country, o_site
                        break
                claims.append(
                    RawFactClaim(
                        category="manufacturer",
                        field_name="manufacturer",
                        value={"name": jld_brand, "country": matched_country, "website": matched_site},
                        evidence=_ev("manufacturer", text[o_start:o_end].strip()),
                    )
                )
                oem_emitted = True
        if not oem_emitted:
            for kw, (oem_name, oem_country, oem_site) in known_oems_all.items():
                m_oem = re.search(rf"\b{re.escape(kw)}\b", oem_scope, re.IGNORECASE)
                if m_oem:
                    m_in_text = re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE)
                    if m_in_text:
                        o_start = max(0, m_in_text.start() - 40)
                        o_end = min(len(text), m_in_text.end() + 80)
                        claims.append(
                            RawFactClaim(
                                category="manufacturer",
                                field_name="manufacturer",
                                value={"name": oem_name, "country": oem_country, "website": oem_site},
                                evidence=_ev("manufacturer", text[o_start:o_end].strip()),
                            )
                        )
                        break

        # Detect compatible / 3rd-party replacement manufacturers (separate from OEM & resellers)
        compat_makers = (
            "AddOn Networks",
            "AddOn",
            "Integral",
            "Axiom",
            "Crucial",
            "Kingston",
            "Arch Memory",
            "Nemix",
            "CMS",
        )
        for cm in compat_makers:
            m_cm = re.search(rf"\b{re.escape(cm)}\b", f"{title} {text[oem_window_start:oem_window_end]}", re.IGNORECASE)
            if m_cm:
                m_cm_text = re.search(rf"\b{re.escape(cm)}\b", text, re.IGNORECASE)
                if m_cm_text:
                    c_s = max(0, m_cm_text.start() - 30)
                    c_e = min(len(text), m_cm_text.end() + 70)
                    claims.append(
                        RawFactClaim(
                            category="compatible_manufacturer",
                            field_name="compatible_manufacturer",
                            value=cm,
                            evidence=_ev("manufacturer", text[c_s:c_e].strip()),
                        )
                    )
                    break

        # Detect supplier price & stock: prefer schema.org/Product JSON-LD first, then price nearest exact PN
        domain = urlparse(url).netloc.replace("www.", "")
        supplier_label = domain.split(".")[0].capitalize() if domain else clean_title[:45]
        if domain:
            supplier_label = f"{supplier_label} ({domain})"
        stock_match = re.search(r"(?<![\-\w])(\d{1,5}\s+(?:in stock|available|units)|in[- ]stock)", text, re.IGNORECASE)
        sold_match = re.search(r"(\d+\+?\s+sold|\d+\s+units\s+(?:sold|procured))", text, re.IGNORECASE)
        cond_val = sold_match.group(1) if sold_match else (jld.get("condition") or "Not found") if jld_matches_pn else "Not found"
        stock_val = (jld.get("availability") if jld_matches_pn and jld.get("availability") else None) or (stock_match.group(1) if stock_match else "Not found")

        if jld_matches_pn and jld.get("price") and jld.get("currency"):
            amt = float(jld["price"])
            cur = str(jld["currency"]).upper()
            # Anchor JSON-LD price evidence to the matching visible price in page text so M6 verifies honestly
            jld_snip = snippet
            for ps, pe, p_amt, _, _ in find_all_prices(text):
                if abs(p_amt - amt) < 0.02:
                    jld_snip = text[max(0, ps - 45) : min(len(text), pe + 85)].strip()
                    break
            pack_n = detect_pack_size(f"{jld.get('name', '')} {title} {text[max(0, pn_idx-60):pn_idx+180]}")
            unit_amt = round(amt / pack_n, 2) if pack_n > 1 else amt
            asking = format_currency_amount(unit_amt, cur)
            if pack_n > 1:
                cond_val = f"Pack of {pack_n} ({format_currency_amount(amt, cur)} lot)"
            claims.append(
                RawFactClaim(
                    category="supplier",
                    field_name="supplier",
                    value={
                        "supplier_name": supplier_label,
                        "country": "Not found",
                        "asking_price": asking,
                        "condition": cond_val,
                        "stock": stock_val,
                    },
                    evidence=_ev("supplier", jld_snip),
                )
            )
        else:
            win_start = max(0, pn_idx - 120)
            win_end = min(len(text), pn_idx + 280)
            all_p = find_all_prices(text[win_start:win_end])
            if not all_p:
                win_start = max(0, pn_idx - 250)
                win_end = min(len(text), pn_idx + 500)
                all_p = find_all_prices(text[win_start:win_end])
            if all_p:
                local_pn_pos = pn_idx - win_start
                def _price_score(item: tuple[int, int, float, str, str]) -> tuple[int, int]:
                    ps, pe, amt_cand, _, _ = item
                    before = text[max(0, win_start + ps - 18) : win_start + ps].lower()
                    ctx = text[max(0, win_start + ps - 30) : min(len(text), win_start + pe + 30)].lower()
                    is_noise = 1 if any(w in ctx for w in ("shipping", "delivery", "freight", "cable", "screw", "bracket")) and "cable" not in description.lower() else 0
                    # M3: Prefer current/sale price ('Now', 'Sale', 'Our price') over old/strikethrough ('Was', 'MSRP', 'List')
                    is_old_price = 1 if re.search(r"\b(was|msrp|list|reg\.?|rrp|compare at)\b", before) else 0
                    is_current = -1 if re.search(r"\b(now|sale|our price|special)\b", before) else 0
                    is_tiny_fee = 1 if (amt_cand < 10.0 and any(k in description.lower() for k in ("ssd", "hdd", "nvme", "dimm", "server", "cpu", "switch"))) else 0
                    return (is_noise + is_old_price + is_tiny_fee + is_current, abs(ps - local_pn_pos))
                picked = min(all_p, key=_price_score)
                ps, pe, amt, cur, raw_p = picked
                abs_s = win_start + ps
                abs_e = win_start + pe
                p_start = max(0, abs_s - 45)
                p_end = min(len(text), abs_e + 85)
                p_ctx = text[max(0, abs_s - 80) : min(len(text), abs_e + 80)]
                pack_n = detect_pack_size(f"{title} {p_ctx}")
                unit_amt = round(amt / pack_n, 2) if pack_n > 1 else amt
                asking = format_currency_amount(unit_amt, cur) if pack_n > 1 else raw_p
                if pack_n > 1:
                    cond_val = f"Pack of {pack_n} ({raw_p} lot)"
                claims.append(
                    RawFactClaim(
                        category="supplier",
                        field_name="supplier",
                        value={
                            "supplier_name": supplier_label,
                            "country": "Not found",
                            "asking_price": asking,
                            "condition": cond_val,
                            "stock": stock_val,
                        },
                        evidence=_ev("supplier", text[p_start:p_end].strip()),
                    )
                )

        # Strict buyer detection: require a legal entity suffix + genuine procurement/usage signal
        nav_noise = ("view all", "white box", "switches", "accessories", "monitors", "trusted supplier", "shipping", "menu")
        company_match = re.search(
            r"\b([A-Z][A-Za-z0-9&.\- ]{2,40}\s(?:Ltd|GmbH|Inc|Corp|LLC|Pvt|PLC|AG|BV))\b",
            text,
        )
        buyer_emitted = False
        if company_match:
            comp_name = company_match.group(1).strip()
            c_start = max(0, company_match.start() - 40)
            c_end = min(len(text), company_match.end() + 90)
            ctx = text[c_start:c_end].strip()
            ctx_low = ctx.lower()
            # M5: Require explicit purchase/procurement phrasing AND exact PN in same window; never match 'awarded best reseller'
            is_award_noise = bool(re.search(r"awarded\s+(?:best|top|premier|partner|reseller)", ctx_low))
            has_buyer_signal = (not is_award_noise) and exact_part_number_match(part_number, ctx) and bool(
                re.search(
                    r"\b(procured|purchased|bought|purchase order|rfq|tender|awarded contract)\b",
                    ctx_low,
                )
            )
            if has_buyer_signal and not any(n in ctx_low for n in nav_noise):
                is_confirmed = bool(
                    re.search(r"\b(procured|purchased|bought|purchase order|tender|awarded contract)\b", ctx_low)
                )
                email_m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)
                phone_m = re.search(r"(?:\+\d{1,3}[\s\-]?)?(?:\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4})", text)
                contact_parts = []
                if email_m:
                    contact_parts.append(email_m.group(0))
                if phone_m:
                    contact_parts.append(phone_m.group(0))
                contact_str = ", ".join(contact_parts) if contact_parts else "Not found in public source"
                claims.append(
                    RawFactClaim(
                        category="buyer",
                        field_name="buyer",
                        value={
                            "company_name": comp_name,
                            "country": "Not found",
                            "signal": "confirmed_purchase" if is_confirmed else "machine_service",
                            "machines_linked": [f"Contact: {contact_str}"],
                        },
                        evidence=_ev("company", ctx),
                    )
                )
                buyer_emitted = True
        # M5: Never turn arbitrary emails/phones on a seller or google.com page into a fake buyer/dealer lead
        return claims


def get_provider(name: str) -> ResearchProvider:
    if name.lower() == "live":
        return LiveResearchProvider()
    return DemoResearchProvider()
