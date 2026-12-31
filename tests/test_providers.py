"""Tests for SearXNG and Firecrawl collector clients, fallbacks, and health endpoint."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from rel_engine.collectors.firecrawl import FirecrawlClient
from rel_engine.collectors.searxng import SearXNGClient
from rel_engine.models import PartInput
from rel_engine.research import LiveResearchProvider
from rel_engine.web.app import app


def _mock_response(status_code: int, json_data: dict | None = None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data or {}
    return resp


def test_searxng_search_parses_results_and_timestamp():
    client = SearXNGClient(base_url="http://127.0.0.1:8080", timeout=2.0, max_retries=1)
    payload = {
        "results": [
            {
                "url": "https://example.com/part/P30645-001",
                "title": "HPE P30645-001 16GB DDR4",
                "content": "16GB DDR4 2666MHz ECC RDIMM",
                "engine": "duckduckgo",
            }
        ]
    }
    mock_http = MagicMock()
    mock_http.__enter__.return_value.get.return_value = _mock_response(200, payload)
    with patch("rel_engine.collectors.searxng.httpx.Client", return_value=mock_http):
        hits = client.search("P30645-001", count=5)
    assert len(hits) == 1
    assert hits[0].url == "https://example.com/part/P30645-001"
    assert hits[0].engine == "duckduckgo"
    assert hits[0].fetched_at.endswith("Z")


def test_searxng_unreachable_returns_empty_and_unhealthy():
    client = SearXNGClient(base_url="http://127.0.0.1:8080", timeout=1.0, max_retries=1)
    mock_http = MagicMock()
    mock_http.__enter__.return_value.get.side_effect = ConnectionError("refused")
    with patch("rel_engine.collectors.searxng.httpx.Client", return_value=mock_http):
        assert client.search("P30645-001") == []
        hc = client.health_check()
    assert hc["healthy"] is False
    assert hc["provider"] == "searxng"


def test_firecrawl_scrape_parses_markdown_and_timestamp():
    client = FirecrawlClient(base_url="http://127.0.0.1:3002", timeout=3.0, max_retries=1)
    payload = {
        "success": True,
        "data": {
            "markdown": "HPE P30645-001 16GB DDR4 2666MHz ECC RDIMM " * 5,
            "metadata": {"title": "HPE P30645-001 Spec", "statusCode": 200, "sourceURL": "https://example.com/p"},
        },
    }
    mock_http = MagicMock()
    mock_http.__enter__.return_value.post.return_value = _mock_response(200, payload)
    with patch("rel_engine.collectors.firecrawl.httpx.Client", return_value=mock_http):
        res = client.scrape("https://example.com/p")
    assert res.success is True
    assert res.title == "HPE P30645-001 Spec"
    assert res.url == "https://example.com/p"
    assert res.fetched_at.endswith("Z")


def test_research_falls_back_from_searxng_to_serper(monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8080")
    monkeypatch.setenv("SERPER_API_KEY", "test-key-never-exposed")
    provider = LiveResearchProvider(timeout=1.0, max_pages=1)
    provider._serper_cache = {}
    provider._fetched_at_map = {}

    with patch("rel_engine.research.SearXNGClient.search", return_value=[]), patch.object(
        provider, "_search_google_serper", return_value=["https://example.com/serper-hit"]
    ) as mock_serper:
        urls = provider._search_duckduckgo("P30645-001")

    assert urls == ["https://example.com/serper-hit"]
    assert mock_serper.called
    assert provider._last_search_status == "google_serper=200"


def test_providers_health_endpoint_hides_secrets(monkeypatch):
    monkeypatch.setenv("SERPER_API_KEY", "super-secret-value")
    monkeypatch.setenv("GEMINI_API_KEY", "another-secret-value")
    with patch("rel_engine.web.app.SearXNGClient.health_check", return_value={"provider": "searxng", "healthy": False}), patch(
        "rel_engine.web.app.FirecrawlClient.health_check", return_value={"provider": "firecrawl", "healthy": False}
    ):
        client = TestClient(app)
        resp = client.get("/api/providers/health")
    assert resp.status_code == 200
    body = resp.text
    assert "super-secret-value" not in body
    assert "another-secret-value" not in body
    data = resp.json()
    assert data["providers"]["serper_fallback"]["configured"] is True
    assert data["providers"]["gemini"]["configured"] is True
    assert data["providers"]["httpx_beautifulsoup_fallback"]["healthy"] is True
