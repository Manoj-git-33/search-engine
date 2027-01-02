"""Excel (.xlsx) and CSV ingestion with validation and sensitive-data isolation."""

from __future__ import annotations

import csv
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from rel_engine.models import (
    IngestIssue,
    IngestIssueType,
    IngestResult,
    PartInput,
    SensitiveRecord,
)

SENSITIVE_COLUMN_KEYWORDS = (
    "cost",
    "unit_cost",
    "buy_price",
    "purchase_price",
    "sales",
    "sale_price",
    "sell_price",
    "margin",
    "profit",
    "bidder",
    "bid_price",
    "tender_bid",
    "internal",
)

PART_NUMBER_ALIASES = (
    "part_number",
    "part number",
    "part numbers",
    "parts",
    "part_no",
    "part no",
    "part#",
    "pn",
    "p/n",
    "sku",
    "item_code",
    "item code",
)

DESCRIPTION_ALIASES = (
    "description",
    "part_description",
    "part description",
    "desc",
    "item_description",
    "name",
    "product_name",
)


def normalize_part_number(pn: str) -> str:
    """Normalize part number (uppercase, collapse whitespace) preserving hyphens/slashes so AB-12 != AB12 != A/B-12."""
    return re.sub(r"\s+", " ", (pn or "").strip().upper())


def _normalize_header(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _is_sensitive_column(header: str) -> bool:
    norm = _normalize_header(header).replace(" ", "_")
    return any(kw in norm for kw in SENSITIVE_COLUMN_KEYWORDS)


def _col_index_from_ref(cell_ref: str) -> int:
    """Convert Excel cell reference (e.g. 'C4') to 0-based column index."""
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_xlsx_rows(path: Path) -> list[list[str]]:
    """Read first worksheet of an .xlsx file using stdlib zipfile + ElementTree."""
    with zipfile.ZipFile(path, "r") as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root:
                texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                shared_strings.append("".join(texts))

        sheet_names = sorted(
            name
            for name in zf.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        if not sheet_names:
            raise ValueError(f"No worksheets found in {path}")

        sheet_root = ET.fromstring(zf.read(sheet_names[0]))
        rows: list[list[str]] = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_map: dict[int, str] = {}
            max_col = -1
            for cell in row_el:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                ref = cell.attrib.get("r", "")
                col_idx = _col_index_from_ref(ref) if ref else (max_col + 1)
                max_col = max(max_col, col_idx)
                cell_type = cell.attrib.get("t", "")
                val = ""
                if cell_type == "inlineStr":
                    val = "".join(
                        t.text or ""
                        for t in cell.iter()
                        if t.tag.endswith("}t") or t.tag == "t"
                    )
                else:
                    v_el = next(
                        (child for child in cell if child.tag.endswith("}v") or child.tag == "v"),
                        None,
                    )
                    if v_el is not None and v_el.text is not None:
                        if cell_type == "s":
                            idx = int(v_el.text)
                            val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                        else:
                            val = v_el.text
                row_map[col_idx] = val.strip()

            if max_col >= 0:
                rows.append([row_map.get(i, "") for i in range(max_col + 1)])
        return rows


def _read_csv_rows(path: Path) -> list[list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return [[cell.strip() for cell in row] for row in csv.reader(f)]


def ingest_file(file_path: str | Path) -> IngestResult:
    """
    Read an Excel (.xlsx) or CSV file without modifying it.
    Detects missing part numbers, missing descriptions, and duplicates,
    and isolates sensitive commercial columns (cost, sales, bidder).
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")

    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        raw_rows = _read_xlsx_rows(path)
    elif suffix == ".csv":
        raw_rows = _read_csv_rows(path)
    else:
        raise ValueError(f"Unsupported file format '{suffix}'. Use .xlsx or .csv.")

    if not raw_rows:
        raise ValueError(f"Input file '{path}' is empty.")

    # Auto-detect header row within the first 10 rows (in case of title/blank rows at top)
    header_idx = None
    all_header_hints = PART_NUMBER_ALIASES + DESCRIPTION_ALIASES + ("qty", "quantity", "cost", "price")
    for r_i, row in enumerate(raw_rows[:10]):
        norms = [_normalize_header(c) for c in row]
        if any(n in all_header_hints for n in norms):
            header_idx = r_i
            break

    if header_idx is None:
        raise ValueError(
            "No recognized header row found in the first 10 rows. "
            "Include a part number column (e.g. 'Part no', 'Part Number', 'SKU', 'MPN')."
        )

    headers = raw_rows[header_idx]
    norm_headers = [_normalize_header(h) for h in headers]

    pn_idx = next((i for i, h in enumerate(norm_headers) if h in PART_NUMBER_ALIASES), None)
    if pn_idx is None:
        raise ValueError(
            "No recognized part number column header found. "
            f"Detected headers: {', '.join(h for h in headers if h.strip())}"
        )

    # S4: Only accept recognized description headers — never treat a price/cost/sales/bidder column as description
    desc_idx = next(
        (i for i, h in enumerate(norm_headers) if h in DESCRIPTION_ALIASES and not _is_sensitive_column(headers[i])),
        None,
    )

    qty_idx = next((i for i, h in enumerate(norm_headers) if h in ("qty", "quantity", "count")), None)

    sensitive_indices: dict[int, str] = {}
    for i, h in enumerate(headers):
        if i not in (pn_idx, desc_idx, qty_idx) and _is_sensitive_column(h):
            sensitive_indices[i] = h

    valid_parts: list[PartInput] = []
    issues: list[IngestIssue] = []
    seen_parts: dict[str, int] = {}

    data_rows = raw_rows[header_idx + 1 :]
    for offset, row in enumerate(data_rows):
        row_num = header_idx + offset + 2  # 1-based Excel row index
        if not any(cell.strip() for cell in row):
            continue

        pn = row[pn_idx].strip() if pn_idx < len(row) else ""
        desc = row[desc_idx].strip() if (desc_idx is not None and desc_idx < len(row)) else ""

        if pn.strip().upper().rstrip(":") in {"TOTAL", "GRAND TOTAL", "SUBTOTAL", "SUB-TOTAL", "SUM", "SUMMARY"}:
            continue

        if not pn:
            issues.append(
                IngestIssue(
                    row_number=row_num,
                    part_number="",
                    issue_type=IngestIssueType.MISSING_PART_NUMBER,
                    message=f"Row {row_num}: Missing part number (skipped).",
                )
            )
            continue

        if not desc:
            issues.append(
                IngestIssue(
                    row_number=row_num,
                    part_number=pn,
                    issue_type=IngestIssueType.MISSING_DESCRIPTION,
                    message=f"Row {row_num}: Part '{pn}' is missing a description.",
                )
            )

        norm_pn = normalize_part_number(pn)
        if norm_pn in seen_parts:
            issues.append(
                IngestIssue(
                    row_number=row_num,
                    part_number=pn,
                    issue_type=IngestIssueType.DUPLICATE_PART_NUMBER,
                    message=(
                        f"Row {row_num}: Duplicate part number '{pn}' "
                        f"(first seen at row {seen_parts[norm_pn]})."
                    ),
                )
            )
            continue

        seen_parts[norm_pn] = row_num

        sensitive_extra: dict[str, Any] = {}
        if qty_idx is not None and qty_idx < len(row) and row[qty_idx].strip():
            sensitive_extra["QTY"] = row[qty_idx].strip()
        cost_val = None
        sales_val = None
        bidder_val = None
        for idx, col_name in sensitive_indices.items():
            val = row[idx].strip() if idx < len(row) else ""
            if not val:
                continue
            low = col_name.lower()
            if "cost" in low and cost_val is None:
                cost_val = val
            elif "sale" in low and sales_val is None:
                sales_val = val
            elif "bid" in low and bidder_val is None:
                bidder_val = val
            else:
                sensitive_extra[col_name] = val

        valid_parts.append(
            PartInput(
                row_number=row_num,
                part_number=pn,
                description=desc,
                sensitive=SensitiveRecord(
                    cost=cost_val,
                    sales=sales_val,
                    bidder=bidder_val,
                    extra=sensitive_extra,
                ),
            )
        )

    return IngestResult(
        source_file=str(path),
        total_rows=len(data_rows),
        valid_parts=valid_parts,
        issues=issues,
        sensitive_columns_detected=list(sensitive_indices.values()),
    )
