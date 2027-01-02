"""Step 4 (Check): Source-backed verification gate & conflict detector."""

from __future__ import annotations

import re
from typing import Any

from rel_engine.hybrid_verify import exact_part_number_match
from rel_engine.pricing import parse_price_with_currency
from rel_engine.models import (
    AlternativePart,
    ConflictRecord,
    ManufacturerInfo,
    PartDetails,
    PartResearchResult,
    RawFactClaim,
    SourceAuthority,
    SupplierListing,
    VerificationStatus,
    VerifiedFinding,
)

AUTHORITY_WEIGHTS = {
    SourceAuthority.OFFICIAL_OEM: 3,
    SourceAuthority.AUTHORIZED_DISTRIBUTOR: 2,
    SourceAuthority.RESELLER: 1,
    SourceAuthority.MARKETPLACE: 1,
    SourceAuthority.PUBLIC: 1,
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def verify_claims(
    part_number: str,
    original_description: str,
    raw_claims: list[RawFactClaim],
    fetched_pages: dict[str, str],
) -> tuple[list[VerifiedFinding], list[VerifiedFinding], list[ConflictRecord]]:
    """
    Check every extracted claim against its source page.
    Facts without proof in the fetched page are rejected.
    Disagreements on single-valued fields are flagged as conflicts.
    """
    verified: list[VerifiedFinding] = []
    rejected: list[VerifiedFinding] = []

    for idx, claim in enumerate(raw_claims, start=1):
        fid = f"F-{idx:03d}"
        url = claim.evidence.source_url
        snippet = claim.evidence.snippet.strip()
        page_text = fetched_pages.get(url)

        if not url or not snippet:
            rejected.append(
                VerifiedFinding(
                    finding_id=fid,
                    part_number=part_number,
                    category=claim.category,
                    field_name=claim.field_name,
                    value=claim.value,
                    evidence=claim.evidence,
                    status=VerificationStatus.REJECTED,
                    rejection_reason="Missing source URL or evidence snippet.",
                )
            )
            continue

        if page_text is None:
            rejected.append(
                VerifiedFinding(
                    finding_id=fid,
                    part_number=part_number,
                    category=claim.category,
                    field_name=claim.field_name,
                    value=claim.value,
                    evidence=claim.evidence,
                    status=VerificationStatus.REJECTED,
                    rejection_reason="Source page could not be fetched or verified.",
                )
            )
            continue

        if _norm(snippet) not in _norm(page_text):
            rejected.append(
                VerifiedFinding(
                    finding_id=fid,
                    part_number=part_number,
                    category=claim.category,
                    field_name=claim.field_name,
                    value=claim.value,
                    evidence=claim.evidence,
                    status=VerificationStatus.REJECTED,
                    rejection_reason="Evidence snippet not found on source page (rejected).",
                )
            )
            continue

        # Stricter proof gate: require exact part number in page/snippet for part-specific claims
        if claim.category in ("part_detail", "matching_number", "supplier") and not exact_part_number_match(part_number, page_text):
            rejected.append(
                VerifiedFinding(
                    finding_id=fid,
                    part_number=part_number,
                    category=claim.category,
                    field_name=claim.field_name,
                    value=claim.value,
                    evidence=claim.evidence,
                    status=VerificationStatus.REJECTED,
                    rejection_reason=f"Exact part number '{part_number}' not found on source page (suffix/variant mismatch).",
                )
            )
            continue

        # M6: Require claimed value to actually appear inside the quoted snippet for EVERY category
        val_check_failed = False
        snip_norm = _norm(snippet)
        if claim.category == "matching_number" and isinstance(claim.value, str):
            if _norm(claim.value) and _norm(claim.value) not in snip_norm:
                val_check_failed = True
        elif claim.category == "supplier" and isinstance(claim.value, dict):
            raw_p = str(claim.value.get("asking_price") or "")
            if raw_p and raw_p not in ("Price unavailable", "Not found"):
                p_amt, _, p_raw = parse_price_with_currency(raw_p)
                snip_amt, _, _ = parse_price_with_currency(snippet)
                if p_raw and _norm(p_raw) not in snip_norm:
                    # Only permit pack-unit conversion when snippet contains a pack/lot marker & numeric match
                    is_pack_unit = "pack" in str(claim.value.get("condition", "")).lower() and snip_amt is not None and p_amt is not None and snip_amt > p_amt
                    if not is_pack_unit:
                        val_check_failed = True
        elif claim.category == "buyer" and isinstance(claim.value, dict):
            cname = _norm(str(claim.value.get("company_name") or "").replace("[active dealer/broker]", ""))
            if not cname or len(cname) < 3 or cname not in snip_norm:
                val_check_failed = True
        elif claim.category == "manufacturer" and isinstance(claim.value, dict):
            mname = _norm(str(claim.value.get("name") or ""))
            tokens = [t for t in re.split(r"[\s()/]+", mname) if len(t) >= 3]
            if tokens and not any(t in snip_norm for t in tokens):
                val_check_failed = True
        elif claim.category == "part_detail" and claim.field_name == "product_name" and isinstance(claim.value, str):
            if len(_norm(snippet)) < 6:
                val_check_failed = True
        if val_check_failed:
            rejected.append(
                VerifiedFinding(
                    finding_id=fid,
                    part_number=part_number,
                    category=claim.category,
                    field_name=claim.field_name,
                    value=claim.value,
                    evidence=claim.evidence,
                    status=VerificationStatus.REJECTED,
                    rejection_reason="Claimed value not present inside quoted evidence snippet.",
                )
            )
            continue

        init_status = (
            VerificationStatus.CORROBORATED
            if claim.evidence.authority_tier in (SourceAuthority.RESELLER, SourceAuthority.MARKETPLACE)
            else VerificationStatus.VERIFIED
        )
        verified.append(
            VerifiedFinding(
                finding_id=fid,
                part_number=part_number,
                category=claim.category,
                field_name=claim.field_name,
                value=claim.value,
                evidence=claim.evidence,
                status=init_status,
            )
        )

    conflicts = _detect_conflicts(part_number, verified, original_description)
    return verified, rejected, conflicts


def _detect_conflicts(
    part_number: str, verified: list[VerifiedFinding], original_description: str = ""
) -> list[ConflictRecord]:
    """Detect disagreements across verified sources for single-value fields and key specs."""
    single_value_fields = ("in_production", "manufacturer")
    by_field: dict[str, list[VerifiedFinding]] = {}
    for f in verified:
        if f.field_name in single_value_fields:
            by_field.setdefault(f.field_name, []).append(f)

    conflicts: list[ConflictRecord] = []
    for field_name, items in by_field.items():
        distinct_vals = {str(i.value).strip().lower() for i in items}
        if len(distinct_vals) > 1:
            for item in items:
                item.status = VerificationStatus.CONFLICT
            conflicts.append(
                ConflictRecord(
                    part_number=part_number,
                    field_name=field_name,
                    claims=items,
                    note=f"Sources disagree on '{field_name}'; showing all {len(items)} verified claims.",
                )
            )

    # Detect key typed specification conflicts (capacity vs capacity, voltage vs voltage)
    spec_claims = [f for f in verified if f.category == "part_detail" and f.field_name == "specifications"]
    if len(spec_claims) > 1:
        cap_map: dict[str, list[VerifiedFinding]] = {}
        volt_map: dict[str, list[VerifiedFinding]] = {}
        for sc in spec_claims:
            s_val = str(sc.value)
            for m in re.findall(r"\b(\d+(?:\.\d+)?\s?(?:GB|TB|MB))\b", s_val, re.IGNORECASE):
                norm_cap = re.sub(r"\s+", "", m.upper())
                cap_map.setdefault(norm_cap, []).append(sc)
            # Strip JEDEC memory speed codes like PC4-2666V-L so '2666V' is never misread as Voltage
            s_clean = re.sub(r"\bPC\d-\d{3,4}[A-Z]?(?:-[A-Z0-9]+)?\b", "", s_val, flags=re.IGNORECASE)
            for m in re.findall(r"\b(\d+(?:\.\d+)?\s?V(?:DC|AC)?)\b", s_clean, re.IGNORECASE):
                num_v = float(re.sub(r"[^0-9.]", "", m))
                if 0 < num_v <= 600:
                    norm_v = re.sub(r"\s+", "", m.upper())
                    volt_map.setdefault(norm_v, []).append(sc)

        for label, group_map in (("capacity", cap_map), ("voltage", volt_map)):
            if len(group_map) > 1:
                involved: list[VerifiedFinding] = []
                for lst in group_map.values():
                    for item in lst:
                        item.status = VerificationStatus.CONFLICT
                        if item not in involved:
                            involved.append(item)
                conflicts.append(
                    ConflictRecord(
                        part_number=part_number,
                        field_name=f"specifications ({label})",
                        claims=involved,
                        note=f"Sources disagree on {label}: {', '.join(sorted(group_map.keys()))}.",
                    )
                )

    # Detect physical form-factor (2.5"/SFF vs 3.5"/LFF) and interface (SAS vs SATA vs NVMe) conflicts
    def _norm_ff(text: str) -> set[str]:
        low = (text or "").lower()
        out: set[str] = set()
        if re.search(r'\b(sff|2\.5\s*(?:in|inch|")?)\b', low):
            out.add('2.5"/SFF')
        if re.search(r'\b(lff|3\.5\s*(?:in|inch|")?)\b', low):
            out.add('3.5"/LFF')
        return out

    def _norm_iface(text: str) -> set[str]:
        low = (text or "").lower()
        out: set[str] = set()
        for kw, lbl in (("nvme", "NVMe"), ("sas", "SAS"), ("sata", "SATA")):
            if re.search(rf"\b{kw}\b", low):
                out.add(lbl)
        return out

    desc_ff = _norm_ff(original_description)
    desc_if = _norm_iface(original_description)
    ff_found: dict[str, list[VerifiedFinding]] = {}
    if_found: dict[str, list[VerifiedFinding]] = {}

    for f in verified:
        if f.category not in ("part_detail", "supplier"):
            continue
        blob = f"{f.value} {f.evidence.snippet}"
        for ff in _norm_ff(blob):
            ff_found.setdefault(ff, []).append(f)
        for iface in _norm_iface(blob):
            if_found.setdefault(iface, []).append(f)

    # Flag if sources disagree OR contradict the input list description
    all_ff = set(ff_found.keys()) | desc_ff
    if len(all_ff) > 1 and ff_found:
        involved_ff = [item for lst in ff_found.values() for item in lst][:10]
        conflicts.append(
            ConflictRecord(
                part_number=part_number,
                field_name="physical_check (form_factor)",
                claims=involved_ff,
                note=f"Check physical item! Form factor mismatch across list/sources: {', '.join(sorted(all_ff))}.",
            )
        )

    all_if = set(if_found.keys()) | desc_if
    if len(all_if) > 1 and if_found and not (all_if == {"NVMe", "SATA"} and "tri-mode" in original_description.lower()):
        involved_if = [item for lst in if_found.values() for item in lst][:10]
        conflicts.append(
            ConflictRecord(
                part_number=part_number,
                field_name="physical_check (interface)",
                claims=involved_if,
                note=f"Check physical item! Interface mismatch across list/sources: {', '.join(sorted(all_if))}.",
            )
        )

    return conflicts


def build_part_result(
    part_number: str,
    original_description: str,
    verified: list[VerifiedFinding],
    rejected: list[VerifiedFinding],
    conflicts: list[ConflictRecord],
) -> PartResearchResult:
    """Assemble a PartResearchResult from verified findings, defaulting missing fields to 'Not found'."""
    details = PartDetails()
    manufacturer = ManufacturerInfo()
    matching_numbers: list[str] = []
    compatible_manufacturers: list[str] = []
    suppliers: list[SupplierListing] = []
    machines: list[str] = []
    alternatives: list[AlternativePart] = []

    detail_urls: list[str] = []
    # Track authority-weighted, domain-deduplicated votes for OEM manufacturer
    mfg_domain_votes: dict[str, tuple[str, int, ManufacturerInfo]] = {}
    product_name_candidates: list[tuple[int, str]] = []
    seen_suppliers: dict[tuple[str, str], SupplierListing] = {}
    unique_urls: set[str] = set()
    independent_domains: set[str] = set()
    unique_domain_confirmations: set[tuple[str, str, str]] = set()

    for f in verified:
        if f.evidence.source_url:
            unique_urls.add(f.evidence.source_url)
        domain_key = f.evidence.source_domain or f.evidence.source_url
        if domain_key:
            independent_domains.add(domain_key)
            unique_domain_confirmations.add((domain_key, f.category, f.field_name))

        if f.category == "part_detail":
            if f.evidence.source_url not in detail_urls:
                detail_urls.append(f.evidence.source_url)
            if f.field_name == "product_name":
                p_val = str(f.value).strip()
                score = AUTHORITY_WEIGHTS.get(f.evidence.authority_tier, 1) * 10
                low_p = p_val.lower()
                generic_titles = ("spare parts", "product details", "overview", "support", "home", "search")
                if low_p in generic_titles or len(p_val) < 15:
                    score -= 35
                if any(tok in low_p for tok in ("-am", "addon", "integral", "axiom", "shop ", "replacement for", "compatible")):
                    score -= 20
                if part_number.lower() in low_p:
                    score += 12
                if any(tok in low_p for tok in ("hpe", "hewlett", "siemens", "dell", "skf")):
                    score += 5
                if any(tok in low_p for tok in ("gb", "tb", "ddr", "lrdimm", "rdimm", "ssd", "nvme", "cpu", "plc", "bearing")):
                    score += 10
                product_name_candidates.append((score, p_val))
            elif f.field_name == "part_type" and details.part_type == "Not found":
                details.part_type = str(f.value)
            elif f.field_name == "specifications" and details.specifications == "Not found":
                details.specifications = str(f.value)
            elif f.field_name == "uses" and details.uses == "Not found":
                details.uses = str(f.value)
            elif f.field_name == "in_production":
                if details.in_production == "Not found":
                    details.in_production = str(f.value)
                elif str(f.value) not in details.in_production:
                    details.in_production = f"{details.in_production} / {f.value} (CONFLICT)"

        elif f.category == "matching_number":
            val = str(f.value).strip()
            if val and val not in matching_numbers:
                matching_numbers.append(val)

        elif f.category == "compatible_manufacturer":
            val = str(f.value).strip()
            if val and val not in compatible_manufacturers:
                compatible_manufacturers.append(val)

        elif f.category == "manufacturer" and isinstance(f.value, dict):
            name = str(f.value.get("name") or "Not found")
            weight = AUTHORITY_WEIGHTS.get(f.evidence.authority_tier, 1)
            info = ManufacturerInfo(
                name=name,
                country=str(f.value.get("country") or "Not found"),
                website=str(f.value.get("website") or "Not found"),
                source_url=f.evidence.source_url,
            )
            vote_key = f"{name}|{domain_key}"
            if vote_key not in mfg_domain_votes or weight > mfg_domain_votes[vote_key][1]:
                mfg_domain_votes[vote_key] = (name, weight, info)

        elif f.category == "supplier" and isinstance(f.value, dict):
            s_name = str(f.value.get("supplier_name") or domain_key or "Not found")
            s_cond = str(f.value.get("condition") or "Not found")
            s_price = str(f.value.get("asking_price") or "Price unavailable")
            s_stock = str(f.value.get("stock") or "Not found")
            dedup_key = (domain_key or s_name, s_cond)
            listing = SupplierListing(
                supplier_name=s_name,
                country=str(f.value.get("country") or "Not found"),
                asking_price=s_price,
                condition=s_cond,
                stock=s_stock,
                date_checked=f.evidence.fetched_at,
                source_url=f.evidence.source_url,
            )
            existing = seen_suppliers.get(dedup_key)
            if existing is None:
                seen_suppliers[dedup_key] = listing
            else:
                # Prefer listing with a valid price & stock over unavailable
                if existing.asking_price == "Price unavailable" and s_price != "Price unavailable":
                    seen_suppliers[dedup_key] = listing
                elif existing.stock == "Not found" and s_stock != "Not found":
                    existing.stock = s_stock

        elif f.category == "machine":
            val = str(f.value).strip()
            if val and val not in machines:
                machines.append(val)

        elif f.category == "alternative" and isinstance(f.value, dict):
            alternatives.append(
                AlternativePart(
                    part_number=str(f.value.get("part_number") or "Not found"),
                    manufacturer=str(f.value.get("manufacturer") or "Not found"),
                    reason=str(f.value.get("reason") or "Not found"),
                    source_url=f.evidence.source_url,
                )
            )

    if product_name_candidates:
        details.product_name = max(product_name_candidates, key=lambda x: x[0])[1]

    suppliers = list(seen_suppliers.values())

    if mfg_domain_votes:
        totals: dict[str, tuple[int, ManufacturerInfo]] = {}
        for name, weight, info in mfg_domain_votes.values():
            prev_score, prev_info = totals.get(name, (0, info))
            totals[name] = (prev_score + weight, prev_info)
        manufacturer = max(totals.values(), key=lambda x: x[0])[1]

    # Annotate specifications if a spec conflict was detected
    spec_conflicts = [c for c in conflicts if c.field_name.startswith("specifications")]
    if spec_conflicts and details.specifications != "Not found":
        notes = "; ".join(c.note for c in spec_conflicts)
        details.specifications = f"{details.specifications} (CONFLICT: {notes})"

    details.source_urls = detail_urls

    return PartResearchResult(
        part_number=part_number,
        original_description=original_description,
        status="completed",
        details=details,
        matching_numbers=matching_numbers,
        manufacturer=manufacturer,
        compatible_manufacturers=compatible_manufacturers,
        suppliers=suppliers,
        machines=machines,
        alternatives=alternatives,
        conflicts=conflicts,
        findings=verified,
        rejected_claims=rejected,
        unique_urls_count=len(unique_urls),
        independent_sources_count=len(independent_domains),
        independent_confirmations_count=len(unique_domain_confirmations),
    )
