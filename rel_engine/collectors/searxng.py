"""Self-hosted SearXNG metasearch client (Step 1 / Level 2 discovery).

Provides bounded retries, strict timeouts, UTC timestamps, and health checks.
Never logs or exposes secrets.
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

from rel_engine.models import utc_now_iso

DEFAULT_SEARXNG_URL = "http://127.0.0.1:8080"


class SearXNGHit(BaseModel):
    title: str
    url: str
    snippet: str = ""
    engine: str = ""
    query: str = ""
    fetched_at: str = Field(default_factory=utc_now_iso)


class SearXNGClient:
    """Thin client for a self-hosted SearXNG JSON search endpoint."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        raw_url = base_url if base_url is not None else os.getenv("SEARXNG_URL", "")
        self.base_url = raw_url.strip().rstrip("/")
        self.timeout = timeout
        self.max_retries = max(1, max_retries)

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def health_check(self, timeout: float = 3.0) -> dict[str, Any]:
        """Verify reachability and JSON format availability without throwing."""
        checked_at = utc_now_iso()
        if not self.configured:
            return {
                "provider": "searxng",
                "configured": False,
                "url": "",
                "healthy": False,
                "json_enabled": False,
                "status_code": None,
                "latency_ms": 0,
                "checked_at": checked_at,
                "error": "SEARXNG_URL is not configured",
            }

        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                resp = client.get(f"{self.base_url}/config")
            latency_ms = int((time.monotonic() - t0) * 1000)
            json_ok = False
            enabled_engines = 0
            err = ""
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if isinstance(data, dict) and "engines" in data:
                        json_ok = True
                        enabled_engines = sum(
                            1 for e in data.get("engines", []) if isinstance(e, dict) and e.get("enabled")
                        )
                    else:
                        err = "Unexpected /config JSON payload"
                except ValueError:
                    err = "Response is not valid JSON"
            else:
                err = f"HTTP {resp.status_code}"

            return {
                "provider": "searxng",
                "configured": True,
                "url": self.base_url,
                "healthy": resp.status_code == 200 and json_ok,
                "json_enabled": json_ok,
                "enabled_engines": enabled_engines,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
                "error": err,
            }
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "provider": "searxng",
                "configured": True,
                "url": self.base_url,
                "healthy": False,
                "json_enabled": False,
                "status_code": None,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
            }

    def search(
        self,
        query: str,
        count: int = 10,
        language: str = "en",
        engines: str = "",
        categories: str = "",
    ) -> list[SearXNGHit]:
        """Search SearXNG JSON API with bounded retries; returns [] on error for fallback."""
        if not self.configured or not (query or "").strip():
            return []

        params: dict[str, str] = {"q": query.strip(), "format": "json"}
        if language:
            params["language"] = language
        if engines:
            params["engines"] = engines
        if categories:
            params["categories"] = categories

        delay = 0.3
        for attempt in range(1, self.max_retries + 1):
            try:
                with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                    resp = client.get(f"{self.base_url}/search", params=params)
                if resp.status_code == 429 or resp.status_code >= 500:
                    if attempt < self.max_retries:
                        time.sleep(delay)
                        delay *= 2
                        continue
                    return []
                if resp.status_code != 200:
                    return []

                payload = resp.json()
                fetched_at = utc_now_iso()
                hits: list[SearXNGHit] = []
                for item in payload.get("results", []):
                    if not isinstance(item, dict):
                        continue
                    url = str(item.get("url", "")).strip()
                    if not url or not url.startswith(("http://", "https://")):
                        continue
                    hits.append(
                        SearXNGHit(
                            title=str(item.get("title", "")).strip(),
                            url=url,
                            snippet=str(item.get("content", "")).strip(),
                            engine=str(item.get("engine", "")).strip(),
                            query=query.strip(),
                            fetched_at=fetched_at,
                        )
                    )
                    if len(hits) >= count:
                        break
                return hits
            except Exception:
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                return []
        return []
