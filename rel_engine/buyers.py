"""Step 5 (Finding Buyers): Machine-linked buyer classification and scoring."""

from __future__ import annotations

from rel_engine.models import BuyerLead, BuyerType, VerifiedFinding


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

        if country_filter and country.upper() not in country_filter:
            continue

        reasons: list[str] = []
        if signal == "confirmed_purchase":
            buyer_type = BuyerType.CONFIRMED
            score = 92
            reasons.append("Public proof shows company bought or uses this exact part (+70)")
            reasons.append("Verified public tender/purchase source (+22)")
        elif signal == "machine_service":
            buyer_type = BuyerType.PROBABLE
            score = 72
            reasons.append("Company trades, repairs, or operates machines using this part (+55)")
            if linked or machines:
                reasons.append(
                    f"Linked machine match: {', '.join(linked or machines[:2])} (+17)"
                )
        else:
            buyer_type = BuyerType.POTENTIAL
            score = 45
            reasons.append("Company operates in a related industry; no direct part link found (+45)")

        if country_filter and country.upper() in country_filter:
            score = min(100, score + 5)
            reasons.append(f"Matches target country '{country}' (+5)")

        leads.append(
            BuyerLead(
                company_name=company,
                country=country,
                buyer_type=buyer_type,
                score=score,
                reasons=reasons,
                machines_linked=linked,
                proof_snippet=f.evidence.snippet,
                source_url=f.evidence.source_url,
            )
        )

    leads.sort(key=lambda b: b.score, reverse=True)
    return leads
