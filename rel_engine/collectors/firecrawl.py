"""Self-hosted (or cloud) Firecrawl API client (Step 2 / Level 3 extraction).

Provides bounded retries, strict timeouts, UTC timestamps, and health checks.
Never logs or exposes API keys.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Optional, Sequence

import httpx
from pydantic import BaseModel, Field

from rel_engine.models import utc_now_iso

DEFAULT_FIRECRAWL_URL = "http://127.0.0.1:3002"
CLOUD_FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"


class FirecrawlScrapeResult(BaseModel):
    url: str
    title: str = ""
    markdown: str = ""
    html: str = ""
    status_code: Optional[int] = None
    success: bool = False
    error: str = ""
    fetched_at: str = Field(default_factory=utc_now_iso)


class FirecrawlClient:
    """Thin client for Firecrawl `/v1/scrape` and `/health/readiness` endpoints."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        raw_url = base_url if base_url is not None else os.getenv("FIRECRAWL_URL", "")
        self.base_url = raw_url.strip().rstrip("/")
        self.api_key = (api_key if api_key is not None else os.getenv("FIRECRAWL_API_KEY", "")).strip()
        self.timeout = timeout
        self.max_retries = max(1, max_retries)

    @property
    def configured(self) -> bool:
        return bool(self.base_url or self.api_key)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _scrape_endpoints(self) -> list[str]:
        if self.base_url:
            return [f"{self.base_url}/v2/scrape", f"{self.base_url}/v1/scrape"]
        return [CLOUD_FIRECRAWL_SCRAPE_URL, "https://api.firecrawl.dev/v1/scrape"]

    def health_check(self, timeout: float = 3.0) -> dict[str, Any]:
        """Probe Firecrawl `/health/readiness` (falls back to `/health/liveness`)."""
        checked_at = utc_now_iso()
        if not self.base_url:
            return {
                "provider": "firecrawl",
                "configured": bool(self.api_key),
                "url": "",
                "healthy": False,
                "status_code": None,
                "latency_ms": 0,
                "checked_at": checked_at,
                "error": "FIRECRAWL_URL is not configured (cloud key only)" if self.api_key else "FIRECRAWL_URL is not configured",
            }

        t0 = time.monotonic()
        last_status: Optional[int] = None
        last_error = ""
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                for path in ("/health/readiness", "/health/liveness"):
                    resp = client.get(f"{self.base_url}{path}")
                    last_status = resp.status_code
                    if resp.status_code == 200:
                        latency_ms = int((time.monotonic() - t0) * 1000)
                        return {
                            "provider": "firecrawl",
                            "configured": True,
                            "url": self.base_url,
                            "healthy": True,
                            "endpoint": path,
                            "status_code": resp.status_code,
                            "latency_ms": latency_ms,
                            "checked_at": checked_at,
                            "error": "",
                        }
                    last_error = f"{path} returned HTTP {resp.status_code}"
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "provider": "firecrawl",
                "configured": True,
                "url": self.base_url,
                "healthy": False,
                "status_code": last_status,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
                "error": last_error or "Readiness check failed",
            }
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "provider": "firecrawl",
                "configured": True,
                "url": self.base_url,
                "healthy": False,
                "status_code": None,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
            }

    def scrape(
        self,
        url: str,
        formats: Sequence[str] = ("markdown",),
        max_chars: int = 15000,
    ) -> FirecrawlScrapeResult:
        """Scrape a single public URL via Firecrawl with bounded retries."""
        fetched_at = utc_now_iso()
        if not self.configured:
            return FirecrawlScrapeResult(
                url=url,
                success=False,
                error="Firecrawl is not configured",
                fetched_at=fetched_at,
            )

        endpoints = self._scrape_endpoints()
        headers = self._headers()
        payload = {"url": url, "formats": list(formats)}
        delay = 0.5

        for endpoint in endpoints:
            for attempt in range(1, self.max_retries + 1):
                try:
                    with httpx.Client(timeout=self.timeout) as client:
                        resp = client.post(endpoint, headers=headers, json=payload)
                    if resp.status_code == 404 and endpoint != endpoints[-1]:
                        # Older Firecrawl v1 vs newer v2 endpoint fallback
                        break
                    if (resp.status_code == 429 or resp.status_code >= 500) and attempt < self.max_retries:
                        time.sleep(delay)
                        delay *= 2
                        continue
                    if resp.status_code != 200:
                        return FirecrawlScrapeResult(
                            url=url,
                            status_code=resp.status_code,
                            success=False,
                            error=f"HTTP {resp.status_code}",
                            fetched_at=utc_now_iso(),
                        )
                    body = resp.json()
                    data = body.get("data", {}) if isinstance(body, dict) else {}
                    meta = data.get("metadata", {}) if isinstance(data, dict) else {}
                    md_raw = str(data.get("markdown", "") or "")
                    md_clean = re.sub(r"\s+", " ", md_raw).strip()[:max_chars]
                    html_raw = str(data.get("html", "") or "")
                    title = str(meta.get("title") or url).strip()
                    page_status = meta.get("statusCode")
                    return FirecrawlScrapeResult(
                        url=str(meta.get("sourceURL") or url),
                        title=title,
                        markdown=md_clean,
                        html=html_raw,
                        status_code=int(page_status) if isinstance(page_status, int) else resp.status_code,
                        success=bool(body.get("success", True)) and bool(md_clean or html_raw),
                        error="" if (md_clean or html_raw) else "Empty content returned",
                        fetched_at=utc_now_iso(),
                    )
                except Exception as exc:
                    if attempt < self.max_retries:
                        time.sleep(delay)
                        delay *= 2
                        continue
                    return FirecrawlScrapeResult(
                        url=url,
                        success=False,
                        error=f"{type(exc).__name__}: {str(exc)[:160]}",
                        fetched_at=utc_now_iso(),
                    )
        return FirecrawlScrapeResult(
            url=url,
            success=False,
            error="Exhausted retries",
            fetched_at=utc_now_iso(),
        )
