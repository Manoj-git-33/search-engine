"""Shared currency, amount, pack-size, and schema.org/Product JSON-LD parsing helpers.

Single source of truth used by research.py, reports.py, and electromind_bridge.py.
Handles US ($1,450.00), European (€4.560,30 / 4.560,30 €), Indian (₹1,46,200.00 / Rs. 485),
and regional dollars (A$, C$, HK$, S$) without matching ordinary text like '2RS' or 'RS 485'.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from rel_engine.fx import fetch_daily_rates

# Backwards-compatible defaults (runtime conversions always use daily FX API cache via fx.py)
USD_TO_EUR_RATE = 0.86
GBP_TO_EUR_RATE = 1.17
INR_TO_EUR_RATE = 1.0 / 91.0
AUD_TO_EUR_RATE = 0.56
CAD_TO_EUR_RATE = 0.62
HKD_TO_EUR_RATE = 0.11
SGD_TO_EUR_RATE = 0.65

EUR_TO_USD_RATE = 1.0 / USD_TO_EUR_RATE


def get_exchange_rate_info(allow_network: bool = True) -> dict[str, Any]:
    """Return active daily EUR-based rates with rate_date and source."""
    fx = fetch_daily_rates(allow_network=allow_network)
    usd_to_eur = fx.to_eur_factor("USD") or USD_TO_EUR_RATE
    return {
        "base": "EUR",
        "usd_to_eur": round(usd_to_eur, 6),
        "rate_date": fx.rate_date,
        "source": fx.source,
        "currencies": sorted(fx.rates_per_eur.keys()),
    }

_CURRENCY_PREFIX_MAP = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "A$": "AUD",
    "AU$": "AUD",
    "AUD": "AUD",
    "C$": "CAD",
    "CA$": "CAD",
    "CAD": "CAD",
    "HK$": "HKD",
    "HKD": "HKD",
    "S$": "SGD",
    "SG$": "SGD",
    "SGD": "SGD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "₹": "INR",
    "RS.": "INR",
    "INR": "INR",
    "¥": "JPY",
    "JP¥": "JPY",
    "JPY": "JPY",
    "CNY": "CNY",
    "RMB": "CNY",
    "₩": "KRW",
    "KRW": "KRW",
    "CHF": "CHF",
    "SEK": "SEK",
    "NOK": "NOK",
    "DKK": "DKK",
    "PLN": "PLN",
    "ZŁ": "PLN",
    "CZK": "CZK",
    "HUF": "HUF",
    "RON": "RON",
    "BRL": "BRL",
    "R$": "BRL",
    "MXN": "MXN",
    "TRY": "TRY",
    "₺": "TRY",
    "ZAR": "ZAR",
    "NZD": "NZD",
    "NZ$": "NZD",
}

_NUM_PAT = r"\d{1,3}(?:[.,]\d{2,3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
# Require strict word boundaries on alphabetic codes and exclude bare "RS" (avoids '2RS', 'RS 485', 'Drivers 5')
_SYM_CUR = r"(?:US\$|AU\$|CA\$|HK\$|SG\$|NZ\$|A\$|C\$|S\$|R\$|JP¥|[$€£₹¥₩₺])"
_CODE_CUR = r"(?:USD|EUR|GBP|INR|AUD|CAD|HKD|SGD|NZD|JPY|CNY|RMB|KRW|CHF|SEK|NOK|DKK|PLN|CZK|HUF|RON|BRL|MXN|TRY|ZAR|Rs\.)"

PRICE_PATTERN = re.compile(
    rf"(?:(?P<pre_cur>(?<![A-Za-z0-9]){_CODE_CUR}\b|{_SYM_CUR})\s*(?P<pre_num>{_NUM_PAT})(?![A-Za-z0-9])"
    rf"|(?<![A-Za-z0-9])(?P<post_num>{_NUM_PAT})\s*(?P<post_cur>{_CODE_CUR}\b|{_SYM_CUR})(?![A-Za-z0-9]))",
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
    return _CURRENCY_PREFIX_MAP.get(sym.strip().upper().replace(" ", ""))


def parse_price_with_currency(text: object) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """Find first valid price in text; return (amount, iso_currency, raw_match)."""
    if text is None:
        return None, None, None
    m = PRICE_PATTERN.search(str(text))
    if not m:
        return None, None, None
    cur_sym = m.group("pre_cur") or m.group("post_cur")
    num_str = m.group("pre_num") or m.group("post_num")
    amt = parse_amount(num_str)
    cur = _norm_currency(cur_sym)
    if amt is None or not cur:
        return None, None, None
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
    symbols = {
        "USD": "$",
        "EUR": "€",
        "GBP": "£",
        "INR": "₹",
        "AUD": "A$",
        "CAD": "C$",
        "HKD": "HK$",
        "SGD": "S$",
    }
    sym = symbols.get(currency.upper(), f"{currency.upper()} ")
    return f"{sym}{amount:,.2f}"


def to_eur(amount: Optional[float], currency: Optional[str]) -> Optional[float]:
    if amount is None or amount <= 0:
        return None
    fx = fetch_daily_rates(allow_network=False)
    factor = fx.to_eur_factor((currency or "USD").upper())
    if factor is None:
        return None
    return round(amount * factor, 2)


def to_usd(amount: Optional[float], currency: Optional[str]) -> Optional[float]:
    if amount is None or amount <= 0:
        return None
    cur = (currency or "USD").upper()
    if cur == "USD":
        return round(amount, 2)
    fx = fetch_daily_rates(allow_network=False)
    eur_factor = fx.to_eur_factor(cur)
    if eur_factor is None:
        return None
    usd_per_eur = fx.rates_per_eur.get("USD") or EUR_TO_USD_RATE
    return round(amount * eur_factor * usd_per_eur, 2)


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
