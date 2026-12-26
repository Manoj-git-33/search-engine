# REL Engine — Complete CLI Commands Reference

Run all commands from the project root:
```bat
cd "C:\Users\manoj\OneDrive\Documents\REL Engine"
```

---

## 1. Setup & Verification

Check Python version (requires Python 3.11+):
```bat
python --version
```

(Optional) Install package in editable mode so `rel-engine` works as a direct command:
```bat
python -m pip install -e . --no-build-isolation --no-deps
```

Run the automated test suite (`pytest`):
```bat
python -m pytest -v
```

Show CLI help:
```bat
python -m rel_engine --help
```

---

## 2. Generate Sample Input Excel

Create `sample_parts.xlsx` (includes valid parts, duplicates, missing fields, and admin-only Cost/Sales/Bidder columns):
```bat
python -m rel_engine init-demo --output sample_parts.xlsx
```

---

## 3. Single-Part Lookup (No Excel Needed)

Search and verify a single part number directly (shows all buyers globally):
```bat
python -m rel_engine lookup SKF-6205-2RS --provider demo
```

Live public-web lookup for any part number (with `SERPER_API_KEY` set):
```bat
python -m rel_engine lookup 6ES7214-1AG40-0XB0 --provider live
```

---

## 4. Run the 5-Step Intelligence Pipeline (Excel / CSV)

**Offline Demo Mode** (fast deterministic test):
```bat
python -m rel_engine run sample_parts.xlsx --countries US,UK,DE,IN --provider demo --user analyst
```

**Live Public-Web Mode** (for your real Excel or CSV file):
```bat
python -m rel_engine run your_parts.xlsx --countries US,UK,DE,IN --provider live --user analyst
```

See all options for `run`:
```bat
python -m rel_engine run --help
```

---

## 4. Dashboard & Search

Show the summary dashboard & market view by country:
```bat
python -m rel_engine dashboard
```

Search / filter saved results:
```bat
python -m rel_engine search --part SKF
python -m rel_engine search --country IN
python -m rel_engine search --buyer-type Confirmed
python -m rel_engine search --company "Motion"
python -m rel_engine search --country IN --buyer-type Confirmed
```

---

## 5. Inspect Parts (Role-Based Access)

Inspect as **Admin** (shows Cost, Sales, Bidder + all findings, suppliers, buyers, conflicts, rejected claims):
```bat
python -m rel_engine inspect SKF-6205-2RS --user admin
```

Inspect as **Analyst** (sensitive commercial data hidden):
```bat
python -m rel_engine inspect SKF-6205-2RS --user analyst
python -m rel_engine inspect DELL-0X79H3 --user analyst
python -m rel_engine inspect UNKNOWN-9999 --user analyst
```

Inspect with password verification:
```bat
python -m rel_engine inspect SKF-6205-2RS --user admin --password admin123
```

---

## 6. Human Review (Approve / Reject Findings)

Approve a finding after checking its source:
```bat
python -m rel_engine review SKF-6205-2RS F-001 --approve --user analyst
```

Reject a finding:
```bat
python -m rel_engine review SKF-6205-2RS F-009 --reject --user analyst
```

---

## 7. Export Reports (Excel & PDF)

Export both Excel and PDF to `reports\`:
```bat
python -m rel_engine export --format both --out-dir reports
```

Export Excel only:
```bat
python -m rel_engine export --format excel --out-dir reports
```

Export PDF only:
```bat
python -m rel_engine export --format pdf --out-dir reports
```

---

## 8. Users & Roles

List local user accounts and roles (`admin`, `analyst`, `viewer`):
```bat
python -m rel_engine users
```

Default seeded credentials:
- `admin` / `admin123` — Full access (including Cost, Sales, Bidder)
- `analyst` / `analyst123` — Run research, review findings, view non-sensitive data
- `viewer` / `viewer123` — Read-only access
