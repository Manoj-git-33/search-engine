# ElectroMind AI — REL Group Global Intelligence

Prepared for **REL Group** by **Nayaruvi Technologies**.

A unified web portal and CLI engine that accepts inventory lists (Excel/CSV) or single product lookups, discovers real product listings across the web, scrapes verified page evidence, analyzes specifications/pricing/compatibility, and exports professional PDF & Excel reports.

---

## Qwen-Only AI Architecture

In the **Qwen-only AI architecture**, **`qwen3.5:4b`** (running locally through **Ollama** at `http://127.0.0.1:11434`) serves as the **Central AI Controller** that understands user requests, orchestrates external search and scraping tools, analyzes collected evidence, and produces the final recommendation and report.

```mermaid
flowchart TD
    A["User enters product name or uploads Excel / CSV"] --> B["Qwen 3.5 4B (Central AI Controller)\nUnderstands request & decides which tools to call"]
    B --> C["Search Tool\nSearXNG (127.0.0.1:8080) / Serper fallback"]
    C --> D["Scraping Tool\nFirecrawl v2 (127.0.0.1:3002) / HTTPX + BeautifulSoup"]
    D --> E["Qwen Analyses Collected Data\nProduct matching, specs, manufacturer,\nseller & regional comparisons"]
    E --> F["Qwen Recommendation Decision\nBest product, best value & explanation"]
    F --> G["Final AI-Generated Report\nDashboard, PDF & Excel exports"]
```

### Role of Each Component

| Stage | Component | Role |
| --- | --- | --- |
| **Input** | Web Portal / CLI | Accepts a single product query or bulk `.xlsx` / `.csv` inventory upload. Sensitive commercial columns (`Cost`, `Sales`, `Bidder`) are isolated from outbound web queries. |
| **Central AI Controller** | **Ollama `qwen3.5:4b`** (`127.0.0.1:11434`) | Parses product descriptions and abbreviations (`SPS-DRV`, `FRU`, `RDIMM`, `RI`, `SFF`), extracts technical specs, plans search queries, and coordinates downstream tools. |
| **Search Tool** | **SearXNG** (`127.0.0.1:8080`) → **Serper** fallback | Discovers candidate product, datasheet, OEM, distributor, and marketplace URLs using JSON search (`77` enabled engines locally). Automatically falls back to Serper Google Search (and DDG/Bing) when SearXNG returns empty or is unreachable. |
| **Scraping Tool** | **HTTPX + BeautifulSoup** → **Firecrawl v2** (`127.0.0.1:3002`) | Fetches page content fast via HTTPX first, and automatically escalates to self-hosted Firecrawl (`/v2/scrape`, with `/v1/scrape` fallback) when a site returns `403`/`429`/`503` or JS-empty HTML. Preserves exact `source_url` and UTC `fetched_at` timestamps. |
| **Verification & Matching** | Python rules + **Pydantic** + **RapidFuzz** + **Splink/DuckDB** | Confirms every extracted claim matches verbatim source text and enforces compatibility rules (e.g., `RDIMM` != `UDIMM`, `SAS` != `SATA`, capacity/speed differences separated as *similar but different*). |
| **Analysis & Recommendation** | **Qwen 3.5 4B** + **Pandas** | Compares manufacturer, seller offers, shipping-adjusted total comparable cost, regional pricing, and produces the best-product / best-value decision and explanation. |
| **Storage & Reporting** | **SQLite** + **ReportLab** + **OpenPyXL** + **FastAPI** | Stores inventory, evidence, and verification results; serves the interactive dashboard and exports role-scoped PDF and Excel reports. |

> **Implementation note:** The current codebase already runs `qwen3.5:4b` via Ollama inside [`rel_engine/electromind_bridge.py`](rel_engine/electromind_bridge.py) (with deterministic fallback if CPU inference exceeds the timeout), SearXNG (`rel_engine/collectors/searxng.py`), Firecrawl v2 (`rel_engine/collectors/firecrawl.py`), Serper/HTTPX fallbacks, verification, and PDF/Excel export. Optional Gemini extraction remains available in `rel_engine/research.py` only when `GEMINI_API_KEY` is configured; leave it unset if running strictly Qwen-only.

---

## Project Structure

```text
search-engine/
├── rel_engine/
│   ├── collectors/
│   │   ├── searxng.py          # Self-hosted SearXNG JSON client + health check
│   │   ├── firecrawl.py        # Self-hosted Firecrawl /v2/scrape client + health check
│   │   ├── fetcher.py          # HTTP-first fetcher with robots.txt & snapshots
│   │   ├── brave.py            # Optional Brave Search API collector
│   │   └── ebay.py             # Optional eBay Browse API collector
│   ├── web/
│   │   ├── app.py              # FastAPI backend, uploads, lookup, exports, /api/providers/health
│   │   └── static/             # Frontend dashboard UI
│   ├── electromind_bridge.py   # Ollama Qwen 3.5 4B controller, normalization & compatibility audit
│   ├── multi_search.py         # 3-level configurable search registry (SearXNG / Serper / Brave)
│   ├── research.py             # Live research pipeline with automatic fallbacks & timestamps
│   ├── extractor.py            # Evidence-backed field extraction
│   ├── hybrid_verify.py        # Quote/part-number verification helpers
│   ├── market_analysis.py      # Price range & margin analysis
│   ├── verifier.py             # Claim verification & conflict detection
│   ├── buyers.py               # Buyer scoring & classification
│   ├── ingest.py               # Excel/CSV ingestion & sensitive-column isolation
│   ├── reports.py              # PDF (ReportLab) & Excel (OpenPyXL) report generation
│   ├── storage.py              # Local SQLite persistence & RBAC audit log
│   ├── models.py               # Pydantic data models & UTC timestamp helper
│   ├── auth.py                 # Role permissions (admin / analyst / viewer)
│   └── cli.py                  # CLI entry point
├── scripts/
│   └── pilot_5_parts.py        # 5-part pilot pipeline script
├── tests/
│   ├── test_providers.py       # SearXNG, Firecrawl, fallback & health-check tests
│   └── test_hybrid_pipeline.py # Hybrid verification pipeline tests
├── .env.example                # Environment variable template (never commit .env)
└── README.md
```

---

## Quick Setup for a New Machine (One Command)

### Prerequisites
1. **Python 3.13** (`py -3.13`)
2. **Docker Desktop** (running, WSL 2 backend)
3. **Ollama** from [ollama.com](https://ollama.com)

### 1-Command Setup (Windows PowerShell)

```powershell
git clone -b feature-ui-keerthi https://github.com/Manoj-git-33/search-engine.git
cd search-engine
powershell -ExecutionPolicy Bypass -File .\setup_services.ps1
```

`setup_services.ps1` automatically:
1. Installs all Python dependencies from `requirements.txt` (including `splink`, `duckdb`, `rapidfuzz`, `reportlab`, `fastapi`, `httpx`).
2. Creates `.env` from `.env.example` (if missing).
3. Generates a random `secret_key` into `services/searxng/core-config/settings.yml` and starts **SearXNG** on `http://127.0.0.1:8080`.
4. Starts **Firecrawl v2** using official prebuilt GHCR images (`services/firecrawl/docker-compose.yml`) on `http://127.0.0.1:3002` — no Go/Rust source build needed.
5. Pulls **`qwen3.5:4b`** (~3.3 GB) in Ollama if missing.

---

## Manual Setup & Local Services

### 1. Python Environment

```powershell
py -3.13 -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and configure the URLs (never commit `.env` or API keys):

```env
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3.5:4b
SEARXNG_URL=http://127.0.0.1:8080
FIRECRAWL_URL=http://127.0.0.1:3002

# Optional fallback / alternative keys (leave blank for Qwen-only + SearXNG/Firecrawl)
SERPER_API_KEY=
FIRECRAWL_API_KEY=
GEMINI_API_KEY=
BRAVE_API_KEY=
EBAY_CLIENT_ID=
EBAY_CLIENT_SECRET=
XAI_API_KEY=
```

### 2. Local Services (Docker Desktop + Ollama)

- **Ollama + Qwen 3.5 4B:**
  ```powershell
  ollama pull qwen3.5:4b
  ```
  Verify: `http://127.0.0.1:11434/api/tags`

- **SearXNG (`127.0.0.1:8080`):**
  ```powershell
  cd services/searxng
  copy .env.example .env
  mkdir core-config
  copy settings.template.yml core-config\settings.yml
  # Replace REPLACE_WITH_RANDOM_64_HEX_SECRET in core-config\settings.yml with a random hex key
  docker compose up -d
  ```
  Verify UI: `http://127.0.0.1:8080/` · Config check: `http://127.0.0.1:8080/config`

- **Firecrawl v2 (`127.0.0.1:3002`):**
  ```powershell
  cd services/firecrawl
  copy .env.example .env
  docker compose up -d
  ```
  Verify readiness: `http://127.0.0.1:3002/health/readiness`

---

## Running the Web Portal

```powershell
py -3.13 -m uvicorn rel_engine.web.app:app --host 127.0.0.1 --port 8000
```

- **Web Dashboard:** `http://127.0.0.1:8000/`
- **Provider Health Check:** `http://127.0.0.1:8000/api/providers/health` (returns live health status for SearXNG, Firecrawl, and fallback flags without exposing any secrets)

### Key API Endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/providers/health` | Live status of SearXNG, Firecrawl, Serper fallback, HTTPX fallback |
| `POST` | `/api/upload` | Upload `.xlsx` / `.csv` batch and run research job |
| `GET` | `/api/jobs/{job_id}` | Poll batch job progress and results |
| `POST` | `/api/lookup` | Single-part live or demo lookup |
| `POST` | `/api/parts/{part_number}/ai-analyze` | Run Qwen 3.5 4B understanding, compatibility audit & price analysis |
| `GET` | `/api/jobs/{job_id}/export/pdf` | Export PDF report for the uploaded batch only |
| `GET` | `/api/jobs/{job_id}/export/excel` | Export Excel report for the uploaded batch only |
| `GET` | `/api/export/pdf` | Export full-database PDF report |
| `GET` | `/api/export/excel` | Export full-database Excel report |

---

## CLI Quick Start

```powershell
# 1. Generate a sample Excel file
py -3.13 -m rel_engine init-demo --output sample_parts.xlsx

# 2. Run the pipeline (demo or live)
py -3.13 -m rel_engine run sample_parts.xlsx --countries US,UK,DE,IN --provider live --user analyst

# 3. View CLI dashboard / inspect a part
py -3.13 -m rel_engine dashboard
py -3.13 -m rel_engine inspect P30645-001 --user admin

# 4. Export Excel & PDF reports
py -3.13 -m rel_engine export --format both --out-dir reports
```

---

## Seeded Local Users

- `admin` / `admin123` (`admin` — full access including sensitive `Cost`, `Sales`, `Bidder` columns)
- `analyst` / `analyst123` (`analyst` — run research and review findings)
- `viewer` / `viewer123` (`viewer` — read-only)

---

## Verification

```powershell
py -3.13 -m py_compile rel_engine/collectors/searxng.py rel_engine/collectors/firecrawl.py rel_engine/multi_search.py rel_engine/research.py rel_engine/web/app.py
py -3.13 -m pytest tests/test_providers.py -v
```
