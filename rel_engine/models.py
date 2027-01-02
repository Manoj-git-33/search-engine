"""Core data models for REL Group - Global Intelligence Engine."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class UserRole(str, Enum):
    ADMIN = "admin"
    ANALYST = "analyst"
    VIEWER = "viewer"


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    CORROBORATED = "corroborated"
    REJECTED = "rejected"
    CONFLICT = "conflict"
    APPROVED = "approved"
    HUMAN_REJECTED = "human_rejected"


class BuyerType(str, Enum):
    CONFIRMED = "Confirmed"
    PROBABLE = "Probable"
    POTENTIAL = "Potential"


class IngestIssueType(str, Enum):
    MISSING_PART_NUMBER = "missing_part_number"
    MISSING_DESCRIPTION = "missing_description"
    DUPLICATE_PART_NUMBER = "duplicate_part_number"


class IngestIssue(BaseModel):
    row_number: int
    part_number: str = ""
    issue_type: IngestIssueType
    message: str


class SensitiveRecord(BaseModel):
    """Admin-only commercial fields; never exposed to non-admins or web searches."""

    cost: Optional[str] = None
    sales: Optional[str] = None
    bidder: Optional[str] = None
    extra: dict[str, Any] = Field(default_factory=dict)


class PartInput(BaseModel):
    row_number: int
    part_number: str
    description: str = ""
    sensitive: SensitiveRecord = Field(default_factory=SensitiveRecord)


class IngestResult(BaseModel):
    source_file: str
    total_rows: int
    valid_parts: list[PartInput]
    issues: list[IngestIssue]
    sensitive_columns_detected: list[str] = Field(default_factory=list)


class SourceAuthority(str, Enum):
    OFFICIAL_OEM = "official_oem"
    AUTHORIZED_DISTRIBUTOR = "authorized_distributor"
    RESELLER = "reseller"
    MARKETPLACE = "marketplace"
    PUBLIC = "public"


class SourceEvidence(BaseModel):
    source_url: str
    source_title: str = ""
    snippet: str
    fetched_at: str = Field(default_factory=utc_now_iso)
    domain_type: str = "public"  # manufacturer, supplier, company, tender
    authority_tier: SourceAuthority = SourceAuthority.PUBLIC
    source_domain: str = ""


class RawFactClaim(BaseModel):
    """An unverified claim extracted from a fetched web page."""

    category: str  # part_detail, matching_number, manufacturer, supplier, machine, buyer, alternative
    field_name: str
    value: Any
    evidence: SourceEvidence


class VerifiedFinding(BaseModel):
    finding_id: str = ""
    part_number: str
    category: str
    field_name: str
    value: Any
    evidence: SourceEvidence
    status: VerificationStatus = VerificationStatus.VERIFIED
    rejection_reason: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None


class ConflictRecord(BaseModel):
    part_number: str
    field_name: str
    claims: list[VerifiedFinding]
    note: str = "Sources disagree; both values are shown for human review."


class PartDetails(BaseModel):
    product_name: str = "Not found"
    part_type: str = "Not found"
    specifications: str = "Not found"
    uses: str = "Not found"
    in_production: str = "Not found"
    source_urls: list[str] = Field(default_factory=list)


class ManufacturerInfo(BaseModel):
    name: str = "Not found"
    country: str = "Not found"
    website: str = "Not found"
    source_url: str = "Not found"


class SupplierListing(BaseModel):
    supplier_name: str
    country: str = "Not found"
    asking_price: str = "Not found"
    condition: str = "Not found"
    stock: str = "Not found"
    date_checked: str = Field(default_factory=utc_now_iso)
    source_url: str


class BuyerLead(BaseModel):
    company_name: str
    country: str = "Not found"
    buyer_type: BuyerType
    score: int = Field(ge=0, le=100)
    reasons: list[str] = Field(default_factory=list)
    machines_linked: list[str] = Field(default_factory=list)
    proof_snippet: str
    source_url: str


class AlternativePart(BaseModel):
    part_number: str
    manufacturer: str = "Not found"
    reason: str
    source_url: str


class Fact(BaseModel):
    """Open-schema verified technical fact — works for any product type (SSD, bearing, PLC, pump, car part)."""
    name: str
    value: str
    unit: str = ""
    quote: str
    source_url: str
    fetched_at: str = ""
    verified: bool = False
    rejection_reason: Optional[str] = None


class Product(BaseModel):
    """Product-agnostic record learned at search time rather than hardcoded per industry."""
    part_number: str
    category: str = "Unknown"
    brand: Optional[str] = None
    official_domain: Optional[str] = None
    facts: list[Fact] = Field(default_factory=list)
    replacement_numbers: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    countries_searched: list[str] = Field(default_factory=list)
    rate_date: str = ""
    notes: list[str] = Field(default_factory=list)


class PartResearchResult(BaseModel):
    part_number: str
    original_description: str = ""
    status: str = "completed"  # in_progress, completed, failed
    details: PartDetails = Field(default_factory=PartDetails)
    matching_numbers: list[str] = Field(default_factory=list)
    manufacturer: ManufacturerInfo = Field(default_factory=ManufacturerInfo)
    compatible_manufacturers: list[str] = Field(default_factory=list)
    suppliers: list[SupplierListing] = Field(default_factory=list)
    machines: list[str] = Field(default_factory=list)
    buyers: list[BuyerLead] = Field(default_factory=list)
    alternatives: list[AlternativePart] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    findings: list[VerifiedFinding] = Field(default_factory=list)
    rejected_claims: list[VerifiedFinding] = Field(default_factory=list)
    unique_urls_count: int = 0
    independent_sources_count: int = 0
    independent_confirmations_count: int = 0
    dynamic_product: Optional[Product] = None
    updated_at: str = Field(default_factory=utc_now_iso)
