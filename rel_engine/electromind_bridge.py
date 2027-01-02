"""Unified ElectroMind AI engine integrated directly into REL Group (`rel_engine`).

Combines:
- Ollama Qwen 3.5 4B (`qwen3.5:4b` at `localhost:11434`, fallback to deterministic parser)
- SearXNG discovery (`http://127.0.0.1:8080`, fallback to Serper)
- Firecrawl extraction (fallback to HTTPX + BeautifulSoup)
- Normalization + Technical Compatibility Rules (RDIMM != UDIMM, SAS != SATA) + RapidFuzz/Splink
- Currency & Market Price Analysis (min/median/max, margin %, recommendation)
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

import httpx
import pandas as pd
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from rel_engine.models import PartResearchResult, SensitiveRecord
from rel_engine.extractor import SCHEMA_INSTRUCTIONS, SYSTEM_PROMPT
from rel_engine.multi_search import DiscoveryOutcome, build_multi_queries
from rel_engine.pricing import parse_price_with_currency, to_usd

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
SEARXNG_URL = os.getenv("SEARXNG_URL", "http://127.0.0.1:8080").rstrip("/")

ABBREVIATION_MAP = {
    "SPS-DRV": "Spare Part Drive",
    "SPS": "Spare Part",
    "FRU": "Field Replaceable Unit",
    "RI": "Read Intensive",
    "MU": "Mixed Use",
    "WI": "Write Intensive",
    "BC": "Basic Carrier",
    "LP": "Low Profile",
    "LPC": "Low Profile Carrier",
    "SC": "Smart Carrier",
    "SFF": 'Small Form Factor (2.5")',
    "LFF": 'Large Form Factor (3.5")',
    "RDIMM": "Registered ECC DIMM",
    "UDIMM": "Unbuffered DIMM",
    "LRDIMM": "Load-Reduced DIMM",
}

MANUFACTURER_ALIASES = {
    "hewlett packard enterprise": "HPE",
    "hewlett-packard": "HPE",
    "hpe": "HPE",
    "dell technologies": "Dell",
    "dell": "Dell",
    "sk hynix": "SK Hynix",
    "samsung": "Samsung",
    "micron": "Micron",
    "kingston": "Kingston",
    "nvidia": "NVIDIA",
    "intel": "Intel",
    "lenovo": "Lenovo",
    "cisco": "Cisco",
    "seagate": "Seagate",
    "solidigm": "Solidigm",
    "skf": "SKF",
    "siemens": "Siemens",
}


class CompatibilityAudit(BaseModel):
    supplier_name: str
    source_url: str
    match_type: str  # exact_product_match | compatible_alternative | similar_but_different | incompatible_product | insufficient_information
    similarity_score: float
    compatible: bool
    reason: str
    base_price_usd: Optional[float] = None
    shipping_usd: float = 0.0
    tax_note: str = "Not published"
    price_usd: Optional[float] = None  # Total comparable cost = base + shipping
    condition: str = "Not published"
    stock: str = "Not published"
    date_checked: str = ""


class ElectroMindAnalysis(BaseModel):
    part_number: str
    ai_engine: str
    outcome: DiscoveryOutcome = DiscoveryOutcome.NO_MATCHING_PRODUCT
    generated_queries: list[str] = Field(default_factory=list)
    category: str
    decoded_abbreviations: dict[str, str] = Field(default_factory=dict)
    normalized_manufacturer: Optional[str] = None
    normalized_specs: dict[str, Optional[str]] = Field(default_factory=dict)
    compatibility_audits: list[CompatibilityAudit] = Field(default_factory=list)
    market_min_usd: Optional[float] = None
    market_median_usd: Optional[float] = None
    market_max_usd: Optional[float] = None
    profit_margin_pct: Optional[float] = None
    price_recommendation: str = "Collect verified offers for pricing recommendation."


def _ask_qwen_json(prompt: str, timeout: Optional[float] = None) -> Optional[dict[str, Any]]:
    """Call local Ollama Qwen 3.5 4B (`localhost:11434`) with deterministic extraction options."""
    eff_timeout = timeout if timeout is not None else float(os.getenv("OLLAMA_TIMEOUT", "120"))
    try:
        r = httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "think": False,
                "options": {"temperature": 0, "num_ctx": 8192},
            },
            timeout=eff_timeout,
        )
        if r.status_code != 200:
            return None
        raw = str(r.json().get("response", "")).strip()
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        return json.loads(m.group(0)) if m else json.loads(raw)
    except Exception:
        return None


def _parse_specs(text: str) -> dict[str, Optional[str]]:
    low = (text or "").lower()
    cap_m = re.search(r"\b(\d+(?:\.\d+)?)\s*(tb|gb|mb)\b", low)
    capacity = f"{cap_m.group(1)}{cap_m.group(2).upper()}" if cap_m else None

    mem_type = None
    for kw, lbl in (("rdimm", "RDIMM"), ("udimm", "UDIMM"), ("sodimm", "SODIMM"), ("lrdimm", "LRDIMM")):
        if re.search(rf"\b{kw}\b", low):
            mem_type = lbl
            break

    ddr_m = re.search(r"\b(ddr[345])\b", low)
    generation = ddr_m.group(1).upper() if ddr_m else None

    iface = None
    for kw, lbl in (("nvme", "NVMe"), ("sas", "SAS"), ("sata", "SATA"), ("pcie", "PCIe")):
        if re.search(rf"\b{kw}\b", low):
            iface = lbl
            break

    ff = None
    for kw, lbl in (("sff", 'SFF (2.5")'), ("lff", 'LFF (3.5")'), ("u.2", "U.2"), ("u.3", "U.3"), ("m.2", "M.2")):
        if kw in low:
            ff = lbl
            break

    speed_m = re.search(r"\b(\d{4})\s*mhz\b|\bpc[345]-(\d{4,5})\b", low)
    mem_speed = f"{speed_m.group(1)}MHz" if speed_m and speed_m.group(1) else (f"PC-{speed_m.group(2)}" if speed_m and speed_m.group(2) else None)
    ecc_support = "ECC" if re.search(r"\becc\b", low) else ("Non-ECC" if "non-ecc" in low else None)

    return {
        "capacity": capacity,
        "memory_type": mem_type,
        "generation": generation,
        "memory_speed": mem_speed,
        "ecc_support": ecc_support,
        "interface": iface,
        "form_factor": ff,
    }


def _decode_abbreviations(text: str) -> dict[str, str]:
    tokens = set(re.findall(r"[A-Za-z0-9\-]+", (text or "").upper()))
    return {k: v for k, v in ABBREVIATION_MAP.items() if k in tokens}


def _normalize_mfg(raw: Optional[str]) -> Optional[str]:
    if not raw or raw == "Not found":
        return None
    low = raw.strip().lower()
    for k, v in MANUFACTURER_ALIASES.items():
        if k in low:
            return v
    return raw.strip()


def _parse_usd(raw_price: Optional[str], default_currency: str = "USD") -> Optional[float]:
    if not raw_price or raw_price == "Not found":
        return None
    amt, cur, _ = parse_price_with_currency(raw_price)
    if amt is not None:
        return to_usd(amt, cur)
    # L10: Accept plain numbers (e.g. '50', '80') using default_currency
    from rel_engine.pricing import parse_amount
    plain = parse_amount(raw_price)
    if plain is not None and plain > 0:
        return to_usd(plain, default_currency)
    return None


def extract_page_with_qwen(part_number: str, url: str, page_text: str, timeout: Optional[float] = None) -> Optional[dict[str, Any]]:
    """Run Qwen 3.5 4B using the strict extractor.py prompt (temp=0, num_ctx=8192, think=false)."""
    prompt = (
        f"{SYSTEM_PROMPT}\n\n"
        f"Part number: {part_number}\nSource URL: {url}\n\n"
        f"<page_text>\n{page_text[:12000]}\n</page_text>\n\n"
        f"{SCHEMA_INSTRUCTIONS}"
    )
    return _ask_qwen_json(prompt, timeout=timeout)


def _check_compat(base_specs: dict[str, Optional[str]], cand_text: str) -> tuple[bool, bool, str]:
    """Return (compatible, is_similar_different, reason)."""
    cand_specs = _parse_specs(cand_text)
    for key, label in (
        ("memory_type", "Memory type"),
        ("generation", "DDR generation"),
        ("ecc_support", "ECC support"),
        ("interface", "Interface"),
    ):
        b = base_specs.get(key)
        c = cand_specs.get(key)
        if b and c and b.lower() != c.lower():
            return False, False, f"{label} mismatch: expected {b}, listing states {c}"

    # Capacity or speed difference -> Similar but different (never silently rank as cheapest!)
    for key, label in (("capacity", "Capacity"), ("memory_speed", "Speed")):
        b = base_specs.get(key)
        c = cand_specs.get(key)
        if b and c and b.lower() != c.lower():
            return False, True, f"Similar but different {label}: expected {b}, listing states {c}"

    return True, False, "Specifications compatible"


def _parse_shipping_usd(text: str) -> float:
    low = (text or "").lower()
    if "free shipping" in low:
        return 0.0
    m = re.search(r"ship(?:ping)?[:\s]+\$?\s*(\d+(?:\.\d{1,2})?)", low)
    return round(float(m.group(1)), 2) if m else 0.0


def run_electromind_analysis(
    result: PartResearchResult,
    sensitive: Optional[SensitiveRecord] = None,
    show_sensitive: bool = False,
) -> ElectroMindAnalysis:
    """Run Qwen 3.5 4B understanding + compatibility + RapidFuzz/Splink + margin analysis."""
    full_text = f"{result.part_number} {result.original_description} {result.details.product_name} {result.details.specifications}"

    ai_res = _ask_qwen_json(
        "Return JSON with keys: category (string), manufacturer (string or null), specs (object). "
        f"Part: {result.part_number}. Text: {full_text[:1500]}"
    )
    ai_engine = f"ollama:{OLLAMA_MODEL}" if ai_res else "deterministic_rules"

    category = (ai_res or {}).get("category") or (
        "Enterprise Storage / Drive" if any(k in full_text.lower() for k in ("ssd", "hdd", "nvme", "sas", "sata"))
        else "Server / PC Memory" if any(k in full_text.lower() for k in ("rdimm", "udimm", "ddr4", "ddr5"))
        else "Industrial / IT Hardware"
    )
    specs = _parse_specs(full_text)
    if ai_res and isinstance(ai_res.get("specs"), dict):
        for k, v in ai_res["specs"].items():
            if v not in (None, "", "null") and not specs.get(k):
                specs[str(k)] = str(v)

    mfg = _normalize_mfg((ai_res or {}).get("manufacturer") or result.manufacturer.name)
    abbrs = _decode_abbreviations(full_text)

    audits: list[CompatibilityAudit] = []
    valid_prices: list[float] = []
    seen_offer_keys: set[tuple[str, str]] = set()
    for sup in result.suppliers:
        key = (sup.supplier_name.strip().lower(), str(sup.asking_price or "").strip().lower())
        if key in seen_offer_keys:
            continue
        seen_offer_keys.add(key)

        # M7: Check compatibility against the LISTING's own text/snippet — never our own description!
        matching_snip = next(
            (f.evidence.snippet for f in result.findings if f.category == "supplier" and f.evidence.source_url == sup.source_url),
            "",
        )
        sup_text = f"{sup.supplier_name} {sup.condition} {sup.asking_price} {sup.stock} {matching_snip}".strip()
        compat, sim_diff, reason = _check_compat(specs, sup_text)
        base_usd = _parse_usd(sup.asking_price)
        ship_usd = _parse_shipping_usd(sup_text)
        total_usd = round(base_usd + ship_usd, 2) if base_usd is not None else None
        sim = round(fuzz.token_set_ratio(result.details.product_name.lower(), sup_text.lower()) / 100.0, 3)

        if not compat and sim_diff:
            mtype = "similar_but_different"
        elif not compat:
            mtype = "incompatible_product"
        elif result.part_number.lower() in sup_text.lower() or sim >= 0.65:
            mtype = "exact_product_match"
            if total_usd is not None:
                valid_prices.append(total_usd)
        elif sim >= 0.3:
            mtype = "compatible_alternative"
            if total_usd is not None:
                valid_prices.append(total_usd)
        else:
            mtype = "insufficient_information"

        audits.append(
            CompatibilityAudit(
                supplier_name=sup.supplier_name,
                source_url=sup.source_url,
                match_type=mtype,
                similarity_score=sim,
                compatible=compat,
                reason=reason,
                base_price_usd=base_usd,
                shipping_usd=ship_usd,
                price_usd=total_usd,
                condition=sup.condition,
                stock=sup.stock,
                date_checked=sup.date_checked,
            )
        )

    # Sort compatible offers by lowest total comparable cost
    audits.sort(key=lambda a: (0 if a.compatible else 1, a.price_usd if a.price_usd is not None else 1e9))

    if valid_prices:
        outcome = DiscoveryOutcome.FOUND_WITH_PRICE
    elif result.details.product_name != "Not found" or result.manufacturer.name != "Not found":
        outcome = DiscoveryOutcome.PRODUCT_FOUND_PRICE_UNAVAILABLE
    elif result.alternatives:
        outcome = DiscoveryOutcome.ALTERNATIVES_FOUND
    elif result.unique_urls_count > 0:
        outcome = DiscoveryOutcome.PAGE_INACCESSIBLE
    else:
        outcome = DiscoveryOutcome.NO_MATCHING_PRODUCT

    gen_queries = build_multi_queries(result.part_number, result.original_description, mfg or "")

    p_min = p_med = p_max = None
    if valid_prices:
        s = pd.Series(valid_prices, dtype="float64")
        p_min = round(float(s.min()), 2)
        p_med = round(float(s.median()), 2)
        p_max = round(float(s.max()), 2)

    margin_pct = None
    rec = f"Market median ~${p_med} USD across {len(valid_prices)} comparable offer(s)." if p_med else "Insufficient comparable offers for price recommendation."
    if show_sensitive and sensitive:
        cost_usd = _parse_usd(sensitive.cost)
        sell_usd = _parse_usd(sensitive.sales)
        if cost_usd and sell_usd and sell_usd > 0:
            margin_pct = round(((sell_usd - cost_usd) / sell_usd) * 100.0, 2)
        if sell_usd and p_med:
            if sell_usd > p_max:
                rec = f"Selling price (${sell_usd}) is above market max (${p_max}). Consider aligning near ${p_med}."
            elif sell_usd < p_min:
                rec = f"Selling price (${sell_usd}) is below market min (${p_min}). Opportunity to increase toward ${p_med}."

    return ElectroMindAnalysis(
        part_number=result.part_number,
        ai_engine=ai_engine,
        outcome=outcome,
        generated_queries=gen_queries,
        category=str(category),
        decoded_abbreviations=abbrs,
        normalized_manufacturer=mfg,
        normalized_specs=specs,
        compatibility_audits=audits,
        market_min_usd=p_min,
        market_median_usd=p_med,
        market_max_usd=p_max,
        profit_margin_pct=margin_pct,
        price_recommendation=rec,
    )
