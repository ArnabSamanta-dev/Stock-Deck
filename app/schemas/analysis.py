"""Pydantic schemas for Phase 3 analysis engine: fact sheet, debate, judge, forecast, diff, scenarios."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.feed import AuditLog


class InjectedItemInput(BaseModel):
    """Untrusted feed item submitted with an analysis request."""

    title: str = Field(default="", max_length=300)
    text: str = Field(..., min_length=1, max_length=10000)
    source_label: str = Field(default="User input", max_length=200)


class AnalysisRequest(BaseModel):
    """Caller request to run or retrieve a stock analysis."""

    ticker: str
    horizon_weeks: int = Field(default=4, ge=1, le=12)
    injected_items: list[InjectedItemInput] = Field(default_factory=list, max_length=10)
    use_cache: bool = True


class Fact(BaseModel):
    """Single store-backed or market-data-backed fact with verbatim text."""

    fact_id: str
    text: str
    publisher: str
    tier: str
    source_type: str
    url: str
    retrieved_at: str
    as_of: str | None = None


class FactSheet(BaseModel):
    """Deterministic, capped, verbatim fact sheet for a single ticker."""

    ticker: str
    benchmark: str
    sector: str
    facts: list[Fact] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    coverage_summary: dict[str, Any] = Field(default_factory=dict)
    data_freshness: dict[str, Any] = Field(default_factory=dict)
    sheet_hash: str


class Argument(BaseModel):
    """Validated argument produced by a debate agent."""

    text: str
    fact_ids: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "medium"


class DroppedArgument(BaseModel):
    """Debater argument dropped during deterministic post-validation."""

    text: str
    fact_ids: list[str] = Field(default_factory=list)
    reason: str


class AgentView(BaseModel):
    """Structured output of one debate agent (Bull, Bear, or Forensic Skeptic)."""

    agent: str
    stance: Literal["bullish", "bearish", "skeptic"]
    arguments: list[Argument] = Field(default_factory=list)
    key_risks: list[str] = Field(default_factory=list)
    dropped_arguments: list[DroppedArgument] = Field(default_factory=list)
    model_used: str | None = None
    llm_used: bool = False
    failed: bool = False
    failure_reason: str | None = None


class KeyDriver(BaseModel):
    """Key driver cited by the Judge with supporting fact_ids."""

    driver: str
    fact_ids: list[str] = Field(default_factory=list)


class Verdict(BaseModel):
    """Judge verdict synthesizing validated debate views and facts."""

    direction: Literal["outperform", "underperform", "neutral"]
    direction_label: str = "No meaningful edge (neutral)"
    judge_probability: float | None = None
    rationale: str
    rationale_fact_ids: list[str] = Field(default_factory=list)
    key_drivers: list[KeyDriver] = Field(default_factory=list)
    what_would_change_my_mind: list[str] = Field(default_factory=list)
    uncertainty_flags: list[str] = Field(default_factory=list)
    model_used: str | None = None
    llm_used: bool = False


class ForecastComponents(BaseModel):
    """Transparent decomposition of calibrated probability."""

    judge_probability: float | None = None
    quant_probability: float
    weights: dict[str, float]
    evidence_shrink_factor: float
    final_probability: float
    clamp_range: tuple[float, float] = (0.35, 0.65)
    notes: list[str] = Field(default_factory=list)


class Forecast(BaseModel):
    """Calibrated directional forecast vs Nifty 50 (^NSEI)."""

    question: str
    final_probability: float
    direction: Literal["outperform", "underperform", "neutral"]
    direction_label: str = "No meaningful edge (neutral)"
    components: ForecastComponents
    horizon_weeks: int
    issued_at: str
    benchmark_level_at_issue: float | None = None
    ticker_price_at_issue: float | None = None
    price_basis: str = "unadjusted price return, dividends ignored"


class Diff(BaseModel):
    """Comparison against the previous analysis run for the same (ticker, horizon)."""

    previous_probability: float | None = None
    new_probability: float
    delta: float
    direction_changed: bool
    claims_added: list[str] = Field(default_factory=list)
    claims_removed: list[str] = Field(default_factory=list)
    explanation: str
    reason_codes: list[str] = Field(default_factory=list)
    item_reason_codes: dict[str, list[str]] = Field(default_factory=dict)


class ScenarioForecast(BaseModel):
    """What-if forecast for an unverified forward-looking scenario candidate."""

    label: str = "SCENARIO — what-if only, not the base thesis"
    scenario_text: str
    scenario_type: str
    base_probability: float
    scenario_probability: float
    delta: float
    mechanism_explanation: str
    quantitative: bool
    assumptions: list[str] = Field(default_factory=list)


class GuardrailsBlock(BaseModel):
    """Mandatory educational & paper-trading-only guardrails."""

    paper_trading_only: bool = True
    educational_only: bool = True
    not_sebi_registered: bool = True
    no_guaranteed_returns: bool = True
    disclaimer: str = (
        "Paper trading and educational research only. Not SEBI-registered investment advice. "
        "No guaranteed or assured returns; past performance is not indicative of future results."
    )


class DegradedModeStatus(BaseModel):
    """Tracks whether rule-based fallback was needed."""

    active: bool = False
    message: str | None = None
    reasons: list[str] = Field(default_factory=list)


class AnalysisClaimView(BaseModel):
    """User-facing claim with exact fact_ids, verbatim excerpt, and source URL."""

    claim: str
    fact_ids: list[str] = Field(default_factory=list)
    verbatim_excerpt: str
    url: str


class AnalysisReport(BaseModel):
    """Full Phase 3 analysis report returned by POST /api/analyze."""

    run_id: str
    ticker: str
    benchmark: str
    horizon_weeks: int
    guardrails: GuardrailsBlock = Field(default_factory=GuardrailsBlock)
    fact_sheet_summary: dict[str, Any] = Field(default_factory=dict)
    feed_audit: AuditLog | None = None
    debate: list[AgentView] = Field(default_factory=list)
    verdict: Verdict
    forecast: Forecast
    claims: list[AnalysisClaimView] = Field(default_factory=list)
    diff: Diff | None = None
    scenario_forecasts: list[ScenarioForecast] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    degraded_mode: DegradedModeStatus = Field(default_factory=DegradedModeStatus)
    linter_actions: list[str] = Field(default_factory=list)
    calibration_notes: str = ""
    judge_model_tier: str | None = None
    debaters_model_tier: str | None = None
    llm_summary: dict[str, Any] = Field(default_factory=dict)
    timings: dict[str, float] = Field(default_factory=dict)
    from_cache: bool = False
    risk_and_portfolio: dict[str, Any] | None = None
    plain_language_summary: None = None
