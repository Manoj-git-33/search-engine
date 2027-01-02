"""Step 5 (Finding Buyers): Machine-linked buyer classification and 100-point scoring.

Blueprint rubric (out of 100):
- Bought or imported exact part or proven alternate (Confirmed only): +50
- Sells, repairs, or runs machines that use the part: +25
- Recent activity (last 6 months, tender or listing): +15
- Usable company contact (company email or switchboard phone): +10
"""

from __future__ import annotations

import re

from rel_engine.models import BuyerLead, BuyerType, VerifiedFinding


def _has_company_contact(linked: list[str], snippet: str) -> bool:
    joined = " ".join([*linked, snippet])
    if any(m.startswith("Contact:") and "Not found" not in m for m in linked):
        return True
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", joined):
        return True
    if re.search(r"\+?\d[\d\s\-().]{7,}\d", joined):
        return True
    return False


def score_and_classify_buyers(
    verified_findings: list[VerifiedFinding],
    machines: list[str],
    countries: list[str],
) -> list[BuyerLead]:
    """
    Classify buyer leads into Confirmed, Probable, or Potential,
    assign a transparent 0-100 score with reasons, and filter by target countries.
    """
    country_filter = {c.strip().upper() for c in countries if c.strip()}
    leads: list[BuyerLead] = []

    for f in verified_findings:
        if f.category != "buyer" or not isinstance(f.value, dict):
            continue

        company = str(f.value.get("company_name") or "Unknown Company")
        country = str(f.value.get("country") or "Not found")
        signal = str(f.value.get("signal") or "related_industry")
        linked = [str(x) for x in (f.value.get("machines_linked") or []) if x]

        # L1: Keep buyers whose country is unknown ('Not found') unless explicitly excluded
        if country_filter and "ALL" not in country_filter and country.upper() not in ("NOT FOUND", "") and country.upper() not in country_filter:
            continue

        reasons: list[str] = []
        score = 0

        if signal == "confirmed_purchase":
            buyer_type = BuyerType.CONFIRMED
            score += 50
            reasons.append("Bought or imported exact part / proven alternate (+50)")
            if linked or machines:
                score += 25
                reasons.append(f"Operates/services linked machines: {', '.join(linked or machines[:2])} (+25)")
            score += 15
            reasons.append("Verified purchase/tender text (verify date on source) (+15)")
        elif signal == "machine_service":
            buyer_type = BuyerType.PROBABLE
            score += 25
            reasons.append(
                f"Sells, repairs, or runs machines using this part: {', '.join(linked or machines[:2]) or 'compatible equipment'} (+25)"
            )
            score += 15
            reasons.append("Public listing/service text (verify date on source) (+15)")
        else:
            buyer_type = BuyerType.POTENTIAL
            score += 15
            reasons.append("Related industry activity; no direct part link yet (+15)")

        if _has_company_contact(linked, f.evidence.snippet):
            score += 10
            reasons.append("Usable company contact published (+10)")

        if country_filter and country.upper() in country_filter:
            score = min(100, score + 5)
            reasons.append(f"Matches target country '{country}' (+5)")

        leads.append(
            BuyerLead(
                company_name=company,
                country=country,
                buyer_type=buyer_type,
                score=min(100, score),
                reasons=reasons,
                machines_linked=linked,
                proof_snippet=f.evidence.snippet,
                source_url=f.evidence.source_url,
            )
        )

    leads.sort(key=lambda b: b.score, reverse=True)
    return leads
