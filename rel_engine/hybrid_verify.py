"""Step 4: Deterministic verification & matching rules for the hybrid pipeline.

Rules enforced in code (not by AI):
1. No proof, no value — every non-null field's `exact_quote` must exist verbatim on the saved page.
2. Exact part number match — `P36649-001` does NOT match `P36649-001-02`.
3. Specification check — e.g. `SAS` vs `SATA`, capacity, or form factor disagreement flags the offer.
4. Condition is separate — New, Refurbished, Used, and Pulled prices are never averaged together.
5. Price summary reports low, median, high, count, and flags outliers.
"""

from __future__ import annotations

import re
import statistics
from typing import Optional

from pydantic import BaseModel, Field

from rel_engine.extractor import ExtractedField, PageExtraction


def _norm_ws(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def quote_on_page(quote: str, page_text: str) -> bool:
    """Return True iff `quote` appears verbatim (whitespace-normalized) in `page_text`."""
    q = _norm_ws(quote)
    if len(q) < 2:
        return False
    return q in _norm_ws(page_text)


def exact_part_number_match(target_pn: str, text: str) -> bool:
    """Exact boundary-preserving match so P36649-001 does NOT match P36649-001-02."""
    pn = (target_pn or "").strip()
    if not pn or not text:
        return False
    pattern = re.compile(rf"(?<![A-Za-z0-9\-/]){re.escape(pn)}(?![A-Za-z0-9\-/])", re.IGNORECASE)
    return bool(pattern.search(text))


def normalize_condition(raw: Optional[str]) -> str:
    val = (raw or "").strip().lower()
    if not val:
        return "Not published"
    if "refurb" in val or "reconditioned" in val or "renew" in val:
        return "Refurbished"
    if "pull" in val or "pull-out" in val or "removed" in val:
        return "Pulled"
    if "unused" in val or "new" in val or "factory sealed" in val or "sealed" in val:
        return "New"
    if re.search(r"\bused\b", val) or "pre-owned" in val or "second" in val:
        return "Used"
    return raw.strip() if raw else "Not published"


def _extract_interface(text: str) -> Optional[str]:
    low = (text or "").lower()
    if re.search(r"\bsas\b", low):
        return "SAS"
    if re.search(r"\bsata\b", low):
        return "SATA"
    if re.search(r"\bnvme\b", low):
        return "NVMe"
    return None


def _extract_capacity(text: str) -> Optional[str]:
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(tb|gb)\b", (text or "").lower())
    if m:
        return f"{m.group(1)}{m.group(2).upper()}"
    return None


def check_spec_mismatch(expected_desc: str, extracted_interface: Optional[str], extracted_capacity: Optional[str], page_text: str) -> list[str]:
    """Flag specification disagreements (e.g., SAS expected vs SATA listed)."""
    flags: list[str] = []
    exp_iface = _extract_interface(expected_desc)
    got_iface = _extract_interface(extracted_interface or "") or _extract_interface(page_text)
    if exp_iface and got_iface and exp_iface != got_iface:
        flags.append(f"Interface mismatch: expected {exp_iface}, page states {got_iface}")

    exp_cap = _extract_capacity(expected_desc)
    got_cap = _extract_capacity(extracted_capacity or "")
    if exp_cap and got_cap and exp_cap != got_cap:
        flags.append(f"Capacity mismatch: expected {exp_cap}, page states {got_cap}")
    return flags


class VerifiedEvidenceRow(BaseModel):
    part_number: str
    field_name: str
    value: str
    exact_quote: str
    source_url: str
    snapshot_file: str = ""
    status: str  # verified | rejected | flagged
    rejection_reason: str = ""
    model_used: str = ""


class VerifiedOfferRow(BaseModel):
    part_number: str
    seller: str = "Not published"
    country: str = "Not published"
    price: Optional[float] = None
    currency: str = "Not published"
    tax_note: str = "Not published"
    condition: str = "Not published"
    stock: str = "Not published"
    url: str
    source_type: str = "http"
    spec_flags: list[str] = Field(default_factory=list)
    part_match: bool = True
    outlier_flag: bool = False


class PageCheckResult(BaseModel):
    part_number: str
    url: str
    part_match: bool
    spec_flags: list[str] = Field(default_factory=list)
    evidence: list[VerifiedEvidenceRow] = Field(default_factory=list)
    offer: Optional[VerifiedOfferRow] = None


def verify_extraction(
    part_number: str,
    expected_description: str,
    url: str,
    page_text: str,
    snapshot_file: str,
    extraction: PageExtraction,
    fetch_method: str = "http",
) -> PageCheckResult:
    """Deterministically verify every extracted field against the saved snapshot text."""
    evidence_rows: list[VerifiedEvidenceRow] = []
    verified_values: dict[str, str] = {}

    fields: list[tuple[str, ExtractedField]] = [
        ("part_number_seen", extraction.part_number_seen),
        ("product_name", extraction.product_name),
        ("manufacturer", extraction.manufacturer),
        ("relevant_mfg_part", extraction.relevant_mfg_part),
        ("alternative_part_no", extraction.alternative_part_no),
        ("where_used", extraction.where_used),
        ("seller", extraction.seller),
        ("country", extraction.country),
        ("price", extraction.price),
        ("currency", extraction.currency),
        ("tax_note", extraction.tax_note),
        ("condition", extraction.condition),
        ("stock", extraction.stock),
        ("interface", extraction.interface),
        ("capacity", extraction.capacity),
        ("form_factor", extraction.form_factor),
    ]

    for name, ef in fields:
        if ef.value is None or str(ef.value).strip() == "":
            continue
        val_str = str(ef.value).strip()
        if quote_on_page(ef.exact_quote, page_text):
            evidence_rows.append(
                VerifiedEvidenceRow(
                    part_number=part_number,
                    field_name=name,
                    value=val_str,
                    exact_quote=ef.exact_quote.strip(),
                    source_url=url,
                    snapshot_file=snapshot_file,
                    status="verified",
                    model_used=extraction.model_used,
                )
            )
            verified_values[name] = val_str
        else:
            evidence_rows.append(
                VerifiedEvidenceRow(
                    part_number=part_number,
                    field_name=name,
                    value=val_str,
                    exact_quote=ef.exact_quote.strip(),
                    source_url=url,
                    snapshot_file=snapshot_file,
                    status="rejected",
                    rejection_reason="Exact quote not found verbatim on saved page snapshot.",
                    model_used=extraction.model_used,
                )
            )

    pn_match = exact_part_number_match(part_number, page_text)
    spec_flags = check_spec_mismatch(
        expected_description,
        verified_values.get("interface"),
        verified_values.get("capacity"),
        page_text,
    )

    if not pn_match:
        for row in evidence_rows:
            if row.status == "verified":
                row.status = "rejected"
                row.rejection_reason = f"Exact part number '{part_number}' not found on page (possible suffix/variant mismatch)."

    offer: Optional[VerifiedOfferRow] = None
    if pn_match and ("price" in verified_values or "seller" in verified_values or "stock" in verified_values):
        price_val: Optional[float] = None
        if "price" in verified_values:
            try:
                price_val = float(re.sub(r"[^\d.]", "", verified_values["price"]))
            except ValueError:
                price_val = None
        offer = VerifiedOfferRow(
            part_number=part_number,
            seller=verified_values.get("seller", "Not published"),
            country=verified_values.get("country", "Not published"),
            price=price_val,
            currency=verified_values.get("currency", "Not published"),
            tax_note=verified_values.get("tax_note", "Not published"),
            condition=normalize_condition(verified_values.get("condition")),
            stock=verified_values.get("stock", "Not published"),
            url=url,
            source_type=fetch_method,
            spec_flags=spec_flags,
            part_match=pn_match,
        )

    return PageCheckResult(
        part_number=part_number,
        url=url,
        part_match=pn_match,
        spec_flags=spec_flags,
        evidence=evidence_rows,
        offer=offer,
    )


def summarize_prices_by_condition(offers: list[VerifiedOfferRow]) -> dict[str, dict[str, object]]:
    """Compute low / median / high / count separately per condition & currency (never mix conditions)."""
    buckets: dict[str, list[VerifiedOfferRow]] = {}
    for o in offers:
        if o.price is None or o.spec_flags or not o.part_match:
            continue
        key = f"{o.condition} ({o.currency})"
        buckets.setdefault(key, []).append(o)

    summary: dict[str, dict[str, object]] = {}
    for key, group in sorted(buckets.items()):
        prices = sorted(o.price for o in group if o.price is not None)
        if not prices:
            continue
        med = statistics.median(prices)
        # Flag extreme outliers (>2.5x or <0.4x median when >=3 offers)
        if len(prices) >= 3 and med > 0:
            for o in group:
                if o.price is not None and (o.price > med * 2.5 or o.price < med * 0.4):
                    o.outlier_flag = True
        summary[key] = {
            "low": round(min(prices), 2),
            "median": round(med, 2),
            "high": round(max(prices), 2),
            "count": len(prices),
        }
    return summary
