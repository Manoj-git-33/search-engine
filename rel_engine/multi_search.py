"""3-Level Configurable Multi-Source Search Registry for ElectroMind AI / REL Engine.

Level 1: Search APIs & Official Feeds (Serper, Brave, eBay Browse API)
Level 2: Direct Multi-Engine / Metasearch Discovery (SearXNG)
Level 3: Page Extraction (HTTPX -> Firecrawl -> Playwright)

Returns explicit outcome classification rather than a vague 'Not found':
- found_with_price
- product_found_price_unavailable
- alternatives_found
- page_inaccessible
- no_matching_product
"""

from __future__ import annotations

import os
import ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from enum import Enum
from typing import Callable, Optional

import httpx
from pydantic import BaseModel, Field

_SSL_CTX = ssl.create_default_context()


class DiscoveryOutcome(str, Enum):
    FOUND_WITH_PRICE = "found_with_price"
    PRODUCT_FOUND_PRICE_UNAVAILABLE = "product_found_price_unavailable"
    ALTERNATIVES_FOUND = "alternatives_found"
    PAGE_INACCESSIBLE = "page_inaccessible"
    NO_MATCHING_PRODUCT = "no_matching_product"


class SourceConfig(BaseModel):
    name: str
    level: int  # 1, 2, or 3
    purpose: str
    enabled: bool = True


class CandidateHit(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""
    source_name: str
    level: int


# Configurable registry — add/remove sources without rewriting pipeline logic
DEFAULT_SOURCE_REGISTRY: list[SourceConfig] = [
    SourceConfig(name="serper_google", level=1, purpose="Google Search API (retailers, OEMs, datasheets)", enabled=True),
    SourceConfig(name="brave_search", level=1, purpose="Brave Search API (multi-country discovery)", enabled=True),
    SourceConfig(name="ebay_browse", level=1, purpose="eBay Browse API (live marketplace offers)", enabled=True),
    SourceConfig(name="searxng", level=2, purpose="Self-hosted SearXNG metasearch", enabled=True),
]


import re as _re

_VENDOR_NOISE_TOKENS = {
    "SPS-DRV", "SPS", "FRU", "NTX", "DS", "LPC", "SCC", "SC", "BC", "LP",
    "NHP", "SPL", "W/O", "ASSY", "KIT", "I", "G", "OPT", "SPARE",
}

_SPEC_EXPANSIONS = {
    "RI": "read intensive",
    "MU": "mixed use",
    "WI": "write intensive",
    "SFF": "2.5 inch SFF",
    "LFF": "3.5 inch LFF",
    "DRV": "drive",
    "RDIMM": "ECC RDIMM",
    "UDIMM": "UDIMM",
    "LRDIMM": "ECC LRDIMM",
}


def build_open_spec_query(description: str) -> str:
    """Strip vendor-only spare prefixes/codes to build a brand-agnostic web search query."""
    if not description or not description.strip():
        return ""
    tokens = _re.findall(r"[A-Za-z0-9.+\-/\"]+", description.strip())
    kept: list[str] = []
    for tok in tokens:
        up = tok.upper().strip(",;")
        if up in _VENDOR_NOISE_TOKENS:
            continue
        if up in _SPEC_EXPANSIONS:
            kept.append(_SPEC_EXPANSIONS[up])
        elif up.startswith("SPS-"):
            continue
        else:
            kept.append(tok)
    cleaned = " ".join(kept[:10]).strip()
    return cleaned


def build_multi_queries(part_number: str, description: str = "", manufacturer: str = "") -> list[str]:
    """Generate complementary open whole-internet queries (never restricted to specific websites)."""
    pn = (part_number or "").strip()
    open_spec = build_open_spec_query(description)
    queries = [f'"{pn}" price buy']
    if open_spec:
        queries.append(f"{pn} {open_spec}")
        queries.append(f"{open_spec} enterprise price buy")
        queries.append(f"{open_spec} alternative equivalent price")
    elif manufacturer:
        queries.append(f"{manufacturer.strip()} {pn} price stock")
    else:
        queries.append(f"{pn} price stock datasheet equivalent")
    return list(dict.fromkeys(q for q in queries if q.strip()))


def _query_serper(query: str) -> list[CandidateHit]:
    key = os.getenv("SERPER_API_KEY", "")
    if not key:
        return []
    try:
        with httpx.Client(verify=_SSL_CTX, timeout=10.0) as c:
            r = c.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": key, "Content-Type": "application/json"},
                json={"q": query, "num": 10},
            )
        if r.status_code != 200:
            return []
        return [
            CandidateHit(
                url=str(item.get("link", "")),
                title=str(item.get("title", "")),
                snippet=str(item.get("snippet", "")),
                source_name="serper_google",
                level=1,
            )
            for item in r.json().get("organic", [])
            if item.get("link")
        ]
    except Exception:
        return []


def _query_brave(query: str) -> list[CandidateHit]:
    key = os.getenv("BRAVE_API_KEY", "")
    if not key:
        return []
    try:
        with httpx.Client(verify=_SSL_CTX, timeout=8.0) as c:
            r = c.get(
                "https://api.search.brave.com/res/v1/web/search",
                headers={"Accept": "application/json", "X-Subscription-Token": key},
                params={"q": query, "count": 8},
            )
        if r.status_code != 200:
            return []
        return [
            CandidateHit(
                url=str(item.get("url", "")),
                title=str(item.get("title", "")),
                snippet=str(item.get("description", "")),
                source_name="brave_search",
                level=1,
            )
            for item in r.json().get("web", {}).get("results", [])
            if item.get("url")
        ]
    except Exception:
        return []


def _query_searxng(query: str) -> list[CandidateHit]:
    base = os.getenv("SEARXNG_URL", "").rstrip("/")
    if not base:
        return []
    from rel_engine.collectors.searxng import SearXNGClient

    client = SearXNGClient(base_url=base, timeout=15.0, max_retries=2)
    return [
        CandidateHit(
            url=hit.url,
            title=hit.title,
            snippet=hit.snippet,
            source_name="searxng",
            level=2,
        )
        for hit in client.search(query, count=10)
    ]


_SOURCE_HANDLERS: dict[str, Callable[[str], list[CandidateHit]]] = {
    "serper_google": _query_serper,
    "brave_search": _query_brave,
    "searxng": _query_searxng,
}


def parallel_discover(
    queries: list[str],
    registry: Optional[list[SourceConfig]] = None,
    max_results: int = 20,
) -> list[CandidateHit]:
    """Search all enabled Level 1 & Level 2 sources concurrently and deduplicate URLs."""
    active = [s for s in (registry or DEFAULT_SOURCE_REGISTRY) if s.enabled and s.name in _SOURCE_HANDLERS]
    if not active or not queries:
        return []

    tasks = [(src.name, q) for src in active for q in queries]
    seen_urls: set[str] = set()
    combined: list[CandidateHit] = []

    with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
        futs = [pool.submit(_SOURCE_HANDLERS[name], q) for name, q in tasks]
        for fut in as_completed(futs):
            for hit in fut.result():
                if hit.url and hit.url not in seen_urls:
                    seen_urls.add(hit.url)
                    combined.append(hit)
                    if len(combined) >= max_results:
                        return combined
    return combined
