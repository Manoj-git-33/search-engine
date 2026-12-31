"""Brave Search API collector (Step 1: Find pages).

Do NOT use Google Custom Search JSON API (closed to new customers, ends Jan 1, 2027).
"""

from __future__ import annotations

import os
import time
from typing import Optional

import httpx
from pydantic import BaseModel, Field

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"


class SearchHit(BaseModel):
    title: str
    url: str
    snippet: str = ""
    country: str = ""
    language: str = "en"
    query: str = ""


class BraveSearchClient:
    """Thin rate-limited client for Brave Web Search API."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        min_interval_sec: float = 0.25,
        max_retries: int = 3,
    ) -> None:
        self.api_key = api_key or os.getenv("BRAVE_API_KEY", "")
        self.min_interval_sec = min_interval_sec
        self.max_retries = max_retries
        self._last_call = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_call
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_call = time.monotonic()

    def search(
        self,
        query: str,
        country: str = "",
        count: int = 8,
        language: str = "en",
    ) -> list[SearchHit]:
        """Search Brave for a part-number query (never pass Cost/Sales/Bidder)."""
        if not self.configured:
            return []

        params: dict[str, str | int] = {"q": query, "count": min(count, 20)}
        if country:
            params["country"] = country.upper()
        if language:
            params["search_lang"] = language.lower()

        headers = {
            "Accept": "application/json",
            "X-Subscription-Token": self.api_key,
        }

        delay = 1.0
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                resp = httpx.get(
                    BRAVE_SEARCH_URL,
                    params=params,
                    headers=headers,
                    timeout=15.0,
                )
                if resp.status_code == 429 and attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                resp.raise_for_status()
                payload = resp.json()
                hits: list[SearchHit] = []
                for item in payload.get("web", {}).get("results", []):
                    url = str(item.get("url", "")).strip()
                    if not url:
                        continue
                    hits.append(
                        SearchHit(
                            title=str(item.get("title", "")).strip(),
                            url=url,
                            snippet=str(item.get("description", "")).strip(),
                            country=country.upper(),
                            language=language,
                            query=query,
                        )
                    )
                return hits
            except httpx.HTTPError:
                if attempt == self.max_retries:
                    return []
                time.sleep(delay)
                delay *= 2
        return []

    def search_part(
        self,
        part_number: str,
        countries: Optional[list[str]] = None,
        count_per_query: int = 6,
    ) -> list[SearchHit]:
        """Run exact-quoted part-number searches and deduplicate URLs."""
        seen: set[str] = set()
        results: list[SearchHit] = []
        targets = countries or [""]
        for cc in targets:
            for hit in self.search(f'"{part_number}" price OR datasheet OR buy', country=cc, count=count_per_query):
                if hit.url not in seen:
                    seen.add(hit.url)
                    results.append(hit)
        return results
