# REL Group - Global Intelligence CLI Engine

Prepared for REL Group by Nayaruvi Technologies.

## Quick Start (CLI)

```powershell
# 1. Generate a sample Excel file (includes duplicates, missing fields, and sensitive columns)
python -m rel_engine init-demo --output sample_parts.xlsx

# 2. Run the 5-step intelligence pipeline (Upload -> Research -> Understand -> Check -> Report)
python -m rel_engine run sample_parts.xlsx --countries US,UK,DE,IN --provider demo --user analyst

# 3. View the CLI dashboard
python -m rel_engine dashboard

# 4. Inspect a part (admin sees cost/sales/bidder; analyst/viewer do not)
python -m rel_engine inspect SKF-6205-2RS --user admin
python -m rel_engine inspect DELL-0X79H3 --user analyst

# 5. Search & filter results
python -m rel_engine search --country IN --buyer-type Confirmed

# 6. Approve or reject a finding after checking its source
python -m rel_engine review SKF-6205-2RS F-001 --approve --user analyst

# 7. Export Excel & PDF reports
python -m rel_engine export --format both --out-dir reports
```

## Live Web Mode
Use `--provider live` to query public web pages via `httpx` + `BeautifulSoup`:
```powershell
python -m rel_engine run sample_parts.xlsx --countries US,UK,DE,IN --provider live
```

## Seeded Local Users
- `admin` / `admin123` (role: `admin` — full access including cost, sales, bidder)
- `analyst` / `analyst123` (role: `analyst` — run research, review findings)
- `viewer` / `viewer123` (role: `viewer` — read-only)
