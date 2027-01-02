"""Daily live exchange-rate lookup with local JSON caching and honest rate-date tracking.

Uses Frankfurter (https://api.frankfurter.app/latest?from=EUR — ECB daily reference rates,
no API key required, 30+ ISO currencies). Falls back to clearly labeled offline rates only
when the network is unreachable and no cached file exists.
"""

from __future__ import annotations

import json
import os
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

try:
    import certifi
    _SSL_CTX: ssl.SSLContext | bool = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = True

FRANKFURTER_URL = "https://api.frankfurter.app/latest?from=EUR"
DEFAULT_CACHE_PATH = Path(".rel_engine") / "fx_rates.json"

# Used ONLY when both the live API and local cache are unavailable (always labeled offline).
_OFFLINE_FALLBACK_PER_EUR: dict[str, float] = {
    "EUR": 1.0,
    "USD": 1.16,
    "GBP": 0.85,
    "INR": 91.0,
    "AUD": 1.78,
    "CAD": 1.61,
    "HKD": 9.05,
    "SGD": 1.54,
    "JPY": 164.0,
    "CHF": 0.94,
    "CNY": 8.40,
    "KRW": 1580.0,
    "SEK": 11.2,
    "NOK": 11.7,
    "DKK": 7.46,
    "PLN": 4.28,
    "CZK": 25.1,
    "HUF": 405.0,
    "RON": 4.97,
    "BRL": 6.45,
    "MXN": 23.0,
    "TRY": 40.0,
    "ZAR": 20.5,
    "NZD": 1.96,
}


@dataclass(frozen=True)
class ExchangeRates:
    base: str
    rates_per_eur: dict[str, float]  # 1 EUR = rates_per_eur[CODE] CODE
    rate_date: str
    source: str
    fetched_at: str

    def to_eur_factor(self, currency: str) -> Optional[float]:
        code = (currency or "").strip().upper()
        if code == "EUR":
            return 1.0
        per_eur = self.rates_per_eur.get(code)
        if per_eur is None or per_eur <= 0:
            return None
        return 1.0 / per_eur


_MEM_CACHE: Optional[ExchangeRates] = None


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_cache(cache_path: Path) -> Optional[ExchangeRates]:
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        rates = {str(k).upper(): float(v) for k, v in (data.get("rates_per_eur") or {}).items() if float(v) > 0}
        rates["EUR"] = 1.0
        return ExchangeRates(
            base="EUR",
            rates_per_eur=rates,
            rate_date=str(data.get("rate_date") or ""),
            source=str(data.get("source") or "cache"),
            fetched_at=str(data.get("fetched_at") or ""),
        )
    except Exception:
        return None


def _save_cache(cache_path: Path, fx: ExchangeRates) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(
                {
                    "base": fx.base,
                    "rates_per_eur": fx.rates_per_eur,
                    "rate_date": fx.rate_date,
                    "source": fx.source,
                    "fetched_at": fx.fetched_at,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def fetch_daily_rates(
    cache_path: Optional[Path] = None,
    force_refresh: bool = False,
    allow_network: bool = True,
    timeout: float = 4.0,
) -> ExchangeRates:
    """Return EUR-based daily rates, refreshing from Frankfurter at most once per UTC day."""
    global _MEM_CACHE
    cpath = cache_path or Path(os.getenv("REL_FX_CACHE_PATH", str(DEFAULT_CACHE_PATH)))
    today = _utc_today()

    if not force_refresh and _MEM_CACHE is not None and cache_path is None:
        if _MEM_CACHE.fetched_at.startswith(today) and "frankfurter" in _MEM_CACHE.source:
            return _MEM_CACHE

    cached = _load_cache(cpath)
    if cached and not force_refresh and cached.fetched_at.startswith(today) and "frankfurter" in cached.source:
        if cache_path is None:
            _MEM_CACHE = cached
        return cached

    if allow_network and os.getenv("REL_DISABLE_FX_NETWORK", "").strip().lower() not in {"1", "true", "yes"}:
        try:
            with httpx.Client(verify=_SSL_CTX, timeout=timeout) as client:
                resp = client.get(FRANKFURTER_URL)
            if resp.status_code == 200:
                payload = resp.json()
                raw_rates = payload.get("rates") or {}
                rates = {str(k).upper(): float(v) for k, v in raw_rates.items() if float(v) > 0}
                if rates:
                    rates["EUR"] = 1.0
                    fx = ExchangeRates(
                        base="EUR",
                        rates_per_eur=rates,
                        rate_date=str(payload.get("date") or today),
                        source="frankfurter.app (ECB daily)",
                        fetched_at=datetime.now(timezone.utc).isoformat(),
                    )
                    _save_cache(cpath, fx)
                    if cache_path is None:
                        _MEM_CACHE = fx
                    return fx
        except Exception:
            pass

    if cached:
        if cache_path is None:
            _MEM_CACHE = cached
        return cached

    fallback = ExchangeRates(
        base="EUR",
        rates_per_eur=dict(_OFFLINE_FALLBACK_PER_EUR),
        rate_date=f"offline-fallback ({today})",
        source="offline fallback (FX API unreachable)",
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
    if cache_path is None:
        _MEM_CACHE = fallback
    return fallback


def clear_memory_cache() -> None:
    global _MEM_CACHE
    _MEM_CACHE = None
