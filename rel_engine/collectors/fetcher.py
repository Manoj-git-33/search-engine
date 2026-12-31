"""HTTP-first page fetcher with robots.txt checks, snapshots, and optional Playwright fallback.

Never bypasses blocks or CAPTCHAs: if a site returns 403/429/block, marks source unavailable.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from rel_engine.models import utc_now_iso

DEFAULT_USER_AGENT = "RELGlobalIntelligenceBot/1.0 (+https://www.rel-group.com/)"
DEFAULT_SNAPSHOT_DIR = Path(".rel_engine") / "snapshots"


class PageSnapshot(BaseModel):
    url: str
    domain: str
    status: str  # fetched, unavailable, blocked_robots, js_empty
    http_status: Optional[int] = None
    fetch_method: str = "http"  # http | playwright
    title: str = ""
    text: str = ""
    snapshot_file: str = ""
    error: str = ""
    fetched_at: str = Field(default_factory=utc_now_iso)


def _extract_visible_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
    return title, text


class PageFetcher:
    """Rate-limited HTTP-first fetcher with snapshot storage and optional Playwright fallback."""

    def __init__(
        self,
        snapshot_dir: str | Path = DEFAULT_SNAPSHOT_DIR,
        per_domain_delay_sec: float = 1.0,
        max_retries: int = 3,
        use_playwright_fallback: bool = False,
        respect_robots: bool = True,
    ) -> None:
        self.snapshot_dir = Path(snapshot_dir)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.per_domain_delay_sec = per_domain_delay_sec
        self.max_retries = max_retries
        self.use_playwright_fallback = use_playwright_fallback
        self.respect_robots = respect_robots
        self._last_hit: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser] = {}

    def _allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        rp = self._robots_cache.get(base)
        if rp is None:
            rp = RobotFileParser()
            try:
                resp = httpx.get(
                    f"{base}/robots.txt",
                    headers={"User-Agent": DEFAULT_USER_AGENT},
                    timeout=6.0,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp.allow_all = True
            except httpx.HTTPError:
                rp.allow_all = True
            self._robots_cache[base] = rp
        return rp.can_fetch(DEFAULT_USER_AGENT, url)

    def _throttle(self, domain: str) -> None:
        prev = self._last_hit.get(domain, 0.0)
        elapsed = time.monotonic() - prev
        if elapsed < self.per_domain_delay_sec:
            time.sleep(self.per_domain_delay_sec - elapsed)
        self._last_hit[domain] = time.monotonic()

    def _save_snapshot(self, url: str, text: str) -> str:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        out = self.snapshot_dir / f"{digest}.txt"
        out.write_text(f"URL: {url}\n\n{text}", encoding="utf-8")
        return str(out)

    def _fetch_playwright(self, url: str) -> Optional[tuple[str, str]]:
        """Optional browser fallback ONLY for JS-heavy pages (never bypasses blocks)."""
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
        except ImportError:
            return None
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page(user_agent=DEFAULT_USER_AGENT)
                page.goto(url, wait_until="networkidle", timeout=20000)
                html = page.content()
                browser.close()
            return _extract_visible_text(html)
        except Exception:
            return None

    def fetch(self, url: str) -> PageSnapshot:
        domain = urlparse(url).netloc.lower()
        if not self._allowed_by_robots(url):
            return PageSnapshot(
                url=url,
                domain=domain,
                status="blocked_robots",
                error="Disallowed by robots.txt — request API or written permission instead.",
            )

        delay = 1.0
        last_err = ""
        for attempt in range(1, self.max_retries + 1):
            self._throttle(domain)
            try:
                resp = httpx.get(
                    url,
                    headers={"User-Agent": DEFAULT_USER_AGENT},
                    timeout=15.0,
                    follow_redirects=True,
                )
                if resp.status_code in (401, 403, 451):
                    # Never bypass access blocks or CAPTCHAs.
                    return PageSnapshot(
                        url=url,
                        domain=domain,
                        status="unavailable",
                        http_status=resp.status_code,
                        error=f"Site blocked automated access (HTTP {resp.status_code}). Use official API/feed.",
                    )
                if resp.status_code == 429 and attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code}"
                    if attempt < self.max_retries:
                        time.sleep(delay)
                        delay *= 2
                        continue
                    return PageSnapshot(url=url, domain=domain, status="unavailable", http_status=resp.status_code, error=last_err)

                title, text = _extract_visible_text(resp.text)
                method = "http"
                if len(text) < 250 and self.use_playwright_fallback:
                    pw_res = self._fetch_playwright(url)
                    if pw_res is not None and len(pw_res[1]) > len(text):
                        title, text = pw_res
                        method = "playwright"

                snap_path = self._save_snapshot(url, text)
                return PageSnapshot(
                    url=url,
                    domain=domain,
                    status="fetched",
                    http_status=resp.status_code,
                    fetch_method=method,
                    title=title,
                    text=text,
                    snapshot_file=snap_path,
                )
            except httpx.HTTPError as exc:
                last_err = str(exc)
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
        return PageSnapshot(url=url, domain=domain, status="unavailable", error=last_err or "Fetch failed")
