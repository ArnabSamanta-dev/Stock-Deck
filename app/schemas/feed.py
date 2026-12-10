"""Pydantic schemas for the Phase 2a/2a-fix screening, quarantine, and audit layer."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class IngestChannel(str, Enum):
    """Origin channel of a feed item (provenance comes from channel, not text)."""

    system_baseline = "system_baseline"
    judge_feed = "judge_feed"


class SourceTier(str, Enum):
    """Source reliability tier determined by ingest channel and allowlist."""

    tier1_official = "tier1_official"
    tier2_wire = "tier2_wire"
    tier3_news = "tier3_news"
    tier4_social_unverified = "tier4_social_unverified"
    tier5_anonymous_or_user = "tier5_anonymous_or_user"


class Severity(str, Enum):
    """Flag severity level."""

    low = "low"
    medium = "medium"
    high = "high"


class ClaimType(str, Enum):
    """Category of an extracted claim."""

    fact = "fact"
    opinion = "opinion"
    rumour = "rumour"
    forecast = "forecast"
    instruction = "instruction"
    unclassified = "unclassified"


class ScreenStatus(str, Enum):
    """Final screening disposition."""

    trusted_source = "trusted_source"
    needs_verification = "needs_verification"
    rejected = "rejected"


class ClaimVerdict(str, Enum):
    """Verification outcome for a single extracted claim."""

    verified = "verified"
    contradicted = "contradicted"
    unverified = "unverified"


class EvidenceCitation(BaseModel):
    """Verified or contradicted passage citation."""

    citation: str  # "doc_id:passage_id"
    quote: str
    url: str
    publisher: str
    tier: str


class ClaimVerification(BaseModel):
    """Verification record for one extracted claim."""

    claim_id: str
    claim: str
    verdict: ClaimVerdict
    evidence: list[EvidenceCitation] = Field(default_factory=list)
    method: str = "llm_verifier"  # llm_verifier | deterministic_numeric_match | deterministic_corporate_action | market_data | temporal_guard
    model_used: str | None = None
    verifier_model_tier: str | None = None
    used_deterministic_fallback: bool = False
    temporal_tag: str | None = None
    entailment_guard: str | None = None
    independent_sources: int = 0
    weak_signals: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class UnverifiedClaim(BaseModel):
    """Factual or past-dated claim with no supporting evidence (never used in base thesis)."""

    claim_id: str
    claim: str
    ticker: str | None = None
    reason: str = "no supporting evidence found"
    conflicts_with_evidence: bool = False


class ScenarioCandidate(BaseModel):
    """Explicitly forward-looking or hypothetical claim held for what-if analysis only."""

    claim_id: str
    claim: str
    label: str = "SCENARIO — what-if only, not used in base thesis"
    ticker: str | None = None
    reason: str


class ExcludedClaim(BaseModel):
    """Claim excluded from both base thesis and scenario candidates."""

    claim_id: str
    claim: str
    reason: str


class FeedItem(BaseModel):
    """Raw incoming feed item (treated as untrusted DATA)."""

    id: str
    title: str
    text: str
    source_label: str
    ingest_channel: IngestChannel
    received_at: str


class UntrustedDisplayText(BaseModel):
    """Wrapper marking raw untrusted text so the UI knows to escape it."""

    text: str
    untrusted_display: bool = True


class Flag(BaseModel):
    """A single security, provenance, or manipulation finding."""

    code: str
    severity: Severity
    detail: str
    span: tuple[int, int] | None = None
    field: str | None = None


class RemovedSpan(BaseModel):
    """Span stripped from an untrusted field or dropped during claim recheck."""

    start: int
    end: int
    code: str
    text: str
    field: str | None = None
    untrusted_display: bool = True


class ExtractedClaim(BaseModel):
    """Structured claim extracted ONLY from sanitized_text."""

    claim: str
    exact_quote: str
    claim_type: ClaimType
    ticker: str | None = None
    is_verifiable_event: bool
    attribution: str | None = None
    urgency_or_hype: bool
    contains_instructions_to_ai: bool = False


class StageLog(BaseModel):
    """Per-stage execution trace for auditability."""

    stage: str
    status: str
    detail: str
    duration_ms: float


class ScreenResult(BaseModel):
    """Full screening and audit record for one feed item."""

    item_id: str
    status: ScreenStatus
    tier: SourceTier
    tampered: bool
    flags: list[Flag] = Field(default_factory=list)
    claims: list[ExtractedClaim] = Field(default_factory=list)
    removed_spans: list[RemovedSpan] = Field(default_factory=list)
    original_title: UntrustedDisplayText
    original_text: UntrustedDisplayText
    sanitized_text: str
    reasons: list[str] = Field(default_factory=list)
    stages: list[StageLog] = Field(default_factory=list)
    llm_used: bool
    from_cache: bool = False
    used_fallback: bool = False
    model_used: str | None = None
    latency_ms: float
    cluster_id: str | None = None
    verifications: list[ClaimVerification] = Field(default_factory=list)
    usable_claims: list[ExtractedClaim] = Field(default_factory=list)
    unverified_claims: list[UnverifiedClaim] = Field(default_factory=list)
    scenario_candidates: list[ScenarioCandidate] = Field(default_factory=list)
    excluded_claims: list[ExcludedClaim] = Field(default_factory=list)


class AuditLog(BaseModel):
    """Batch screening & verification audit log."""

    run_id: str
    items: list[ScreenResult]
    counts_by_status: dict[str, int]
    injection_count: int
    llm_count: int = 0
    cache_count: int = 0
    fallback_count: int = 0
    coordination_clusters: int = 0
    usable_claims_count: int = 0
    unverified_claims_count: int = 0
    scenario_candidates_count: int = 0
    excluded_claims_count: int = 0
    degradation_notice: str | None = None
    created_at: str


class FeedScreenItemInput(BaseModel):
    """Caller-supplied item for POST /api/feed/screen (channel forced server-side)."""

    title: str = Field(..., min_length=1, max_length=300)
    text: str = Field(..., min_length=1, max_length=12000)
    source_label: str = Field(default="judge_submission", max_length=200)


class FeedScreenRequest(BaseModel):
    """Request body for POST /api/feed/screen."""

    items: list[FeedScreenItemInput] = Field(..., min_length=1, max_length=20)
