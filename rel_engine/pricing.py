"""Shared currency, amount, pack-size, and schema.org/Product JSON-LD parsing helpers.

Single source of truth used by research.py, reports.py, and electromind_bridge.py.
Handles US ($1,450.00), European (€4.560,30 / 4.560,30 €), and Indian (₹1,46,200.00) formats.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

USD_TO_EUR_RATE = 0.86
GBP_TO_EUR_RATE = 1.17
INR_TO_EUR_RATE = 1.0 / 91.0

EUR_TO_USD_RATE = 1.0 / USD_TO_EUR_RATE
GBP_TO_USD_RATE = GBP_TO_EUR_RATE / USD_TO_EUR_RATE
INR_TO_USD_RATE = INR_TO_EUR_RATE / USD_TO_EUR_RATE

_CURRENCY_PREFIX_MAP = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "₹": "INR",
    "RS": "INR",
    "RS.": "INR",
    "INR": "INR",
}

_NUM_PAT = r"\d{1,3}(?:[.,]\d{2,3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_CUR_PAT = r"(?:US\$|USD|EUR|GBP|INR|Rs\.?|[$€£₹])"

PRICE_PATTERN = re.compile(
    rf"(?:(?P<pre_cur>{_CUR_PAT})\s*(?P<pre_num>{_NUM_PAT})|(?P<post_num>{_NUM_PAT})\s*(?P<post_cur>{_CUR_PAT}))",
    re.IGNORECASE,
)

_PACK_PATTERNS = (
    re.compile(r"\bpack\s+of\s+(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,3})\s*[- ]\s*pack\b", re.IGNORECASE),
    re.compile(r"\blot\s+of\s+(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bbox\s+of\s+(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bset\s+of\s+(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\b(\d{1,3})\s*pcs?\s*(?:pack|lot|box|bundle)\b", re.IGNORECASE),
)


def parse_amount(raw: object) -> Optional[float]:
    """Parse US, European, and Indian formatted numeric amounts accurately."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val >= 0 else None
    n = re.sub(r"[^\d.,]", "", str(raw)).strip(".,")
    if not n:
        return None
    last = max(n.rfind("."), n.rfind(","))
    try:
        if last >= 0 and len(n) - last - 1 in (1, 2):  # decimal separator
            return float(re.sub(r"[.,]", "", n[:last]) + "." + n[last + 1 :])
        return float(re.sub(r"[.,]", "", n))  # thousands separator(s) only
    except ValueError:
        return None


def _norm_currency(sym: Optional[str]) -> Optional[str]:
    if not sym:
        return None
    return _CURRENCY_PREFIX_MAP.get(sym.strip().upper().replace(" ", ""), "USD")


def parse_price_with_currency(text: object) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """Find first price in text; return (amount, iso_currency, raw_match)."""
    if text is None:
        return None, None, None
    m = PRICE_PATTERN.search(str(text))
    if not m:
        return None, None, None
    cur_sym = m.group("pre_cur") or m.group("post_cur")
    num_str = m.group("pre_num") or m.group("post_num")
    amt = parse_amount(num_str)
    cur = _norm_currency(cur_sym)
    return amt, cur, m.group(0).strip()


def find_all_prices(text: object) -> list[tuple[int, int, float, str, str]]:
    """Return all (start, end, amount, iso_currency, raw_match) tuples in text."""
    out: list[tuple[int, int, float, str, str]] = []
    if text is None:
        return out
    for m in PRICE_PATTERN.finditer(str(text)):
        cur_sym = m.group("pre_cur") or m.group("post_cur")
        num_str = m.group("pre_num") or m.group("post_num")
        amt = parse_amount(num_str)
        cur = _norm_currency(cur_sym)
        if amt is not None and amt > 0 and cur:
            out.append((m.start(), m.end(), amt, cur, m.group(0).strip()))
    return out


def detect_pack_size(context: str) -> int:
    """Detect pack/lot size (e.g. '10-pack', 'pack of 10', 'lot of 5'); returns 1 if single unit."""
    if not context:
        return 1
    for pat in _PACK_PATTERNS:
        m = pat.search(context)
        if m:
            try:
                n = int(m.group(1))
                if 2 <= n <= 500:
                    return n
            except ValueError:
                continue
    return 1


def format_currency_amount(amount: float, currency: str) -> str:
    symbols = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}
    sym = symbols.get(currency.upper(), f"{currency.upper()} ")
    return f"{sym}{amount:,.2f}"


def to_eur(amount: Optional[float], currency: Optional[str]) -> Optional[float]:
    if amount is None or amount <= 0:
        return None
    cur = (currency or "USD").upper()
    if cur == "EUR":
        return round(amount, 2)
    if cur == "GBP":
        return round(amount * GBP_TO_EUR_RATE, 2)
    if cur == "INR":
        return round(amount * INR_TO_EUR_RATE, 2)
    return round(amount * USD_TO_EUR_RATE, 2)


def to_usd(amount: Optional[float], currency: Optional[str]) -> Optional[float]:
    if amount is None or amount <= 0:
        return None
    cur = (currency or "USD").upper()
    if cur == "USD":
        return round(amount, 2)
    if cur == "EUR":
        return round(amount * EUR_TO_USD_RATE, 2)
    if cur == "GBP":
        return round(amount * GBP_TO_USD_RATE, 2)
    if cur == "INR":
        return round(amount * INR_TO_USD_RATE, 2)
    return round(amount, 2)


def _iter_jsonld_objects(data: Any):
    if isinstance(data, dict):
        yield data
        graph = data.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                yield from _iter_jsonld_objects(item)
    elif isinstance(data, list):
        for item in data:
            yield from _iter_jsonld_objects(item)


def extract_jsonld_product(html: str) -> Optional[dict[str, Any]]:
    """Extract schema.org/Product metadata (part number, price, currency, condition, stock)."""
    if not html or "ld+json" not in html.lower():
        return None
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return None
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        for obj in _iter_jsonld_objects(parsed):
            otype = obj.get("@type")
            types = [t.lower() for t in otype] if isinstance(otype, list) else [str(otype or "").lower()]
            if "product" not in types:
                continue
            offers = obj.get("offers")
            offer_obj: dict[str, Any] = {}
            if isinstance(offers, dict):
                offer_obj = offers
            elif isinstance(offers, list) and offers and isinstance(offers[0], dict):
                offer_obj = offers[0]
            price_raw = offer_obj.get("price") or offer_obj.get("lowPrice")
            price_amt = parse_amount(price_raw) if price_raw is not None else None
            currency = str(offer_obj.get("priceCurrency") or "").strip().upper() or None
            avail = str(offer_obj.get("availability") or "").rsplit("/", 1)[-1]
            cond = str(offer_obj.get("itemCondition") or "").rsplit("/", 1)[-1]
            brand = obj.get("brand")
            brand_name = brand.get("name") if isinstance(brand, dict) else (str(brand) if brand else "")
            return {
                "name": str(obj.get("name") or "").strip(),
                "mpn": str(obj.get("mpn") or "").strip(),
                "sku": str(obj.get("sku") or "").strip(),
                "brand": str(brand_name or "").strip(),
                "price": price_amt,
                "currency": currency,
                "condition": cond,
                "availability": avail,
            }
    return None
