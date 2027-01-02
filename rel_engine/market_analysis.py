"""Gemini-powered live market research & analysis helper.

Uses `GEMINI_API_KEY` from `.env` (never includes Cost, Sales, or Bidder).
Requests Google Search grounding (`tools: [{"google_search": {}}]`) so current
internet details and source citations are returned for human verification.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GroundedSource(BaseModel):
    title: str = ""
    url: str = ""


class MarketAnalysisResult(BaseModel):
    part_number: str
    model_used: str
    summary: str
    sources: list[GroundedSource] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    grounded: bool = False


def analyze_part_market(
    part_number: str,
    description: str = "",
    countries: Optional[list[str]] = None,
    api_key: Optional[str] = None,
    model: str = "gemini-3.5-flash-lite",
) -> MarketAnalysisResult:
    """Query Gemini with Google Search grounding for current market details & analysis."""
    key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env.")

    country_str = ", ".join(countries) if countries else "Global (US, UK, DE, IN)"
    prompt = (
        f"Perform a concise, factual current-market analysis for this industrial/IT part number:\n"
        f"- Part Number: {part_number}\n"
        f"- Description: {description or 'Not provided'}\n"
        f"- Target Markets: {country_str}\n\n"
        "Cover:\n"
        "1. What the part is, original manufacturer (separate from resellers), and lifecycle status (Active / EOL).\n"
        "2. Current published asking prices and stock availability (separate New vs Refurbished/Used; say 'Not found' if unavailable).\n"
        "3. Known compatible machines/systems and alternative/equivalent part numbers.\n"
        "4. Likely buyer segments (resellers, maintenance providers, data centres, factories) and regions with demand.\n"
        "5. Brief market risk/opportunity note (lead time, scarcity, price spread).\n"
        "Do NOT invent prices or buyers. Clearly mark anything not publicly verified as 'Not found'."
    )

    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    resp = httpx.post(
        f"{GEMINI_API_BASE}/{model}:generateContent",
        headers={"x-goog-api-key": key},
        json=payload,
        timeout=40.0,
    )
    resp.raise_for_status()
    data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini returned no analysis candidates.")

    cand = candidates[0]
    parts = cand.get("content", {}).get("parts", [])
    summary = "\n".join(str(p.get("text", "")) for p in parts if p.get("text")).strip()

    gm = cand.get("groundingMetadata") or {}
    sources: list[GroundedSource] = []
    seen: set[str] = set()
    for ch in gm.get("groundingChunks", []):
        web = ch.get("web") or {}
        url = str(web.get("uri", "")).strip()
        title = str(web.get("title", "")).strip()
        if url and url not in seen:
            seen.add(url)
            sources.append(GroundedSource(title=title or url, url=url))

    queries = [str(q) for q in (gm.get("webSearchQueries") or [])]

    return MarketAnalysisResult(
        part_number=part_number,
        model_used=model,
        summary=summary,
        sources=sources,
        search_queries=queries,
        grounded=bool(sources),
    )
