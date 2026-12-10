"""Pydantic schemas for Phase 4 deterministic risk engine and paper portfolio."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Holding(BaseModel):
    """Single equity holding in the paper portfolio."""

    ticker: str
    sector: str
    quantity: int = Field(ge=0)
    avg_price: float = Field(ge=0.0)
    current_price: float = Field(ge=0.0)
    market_value: float = Field(ge=0.0)
    weight_pct: float = Field(ge=0.0)


class Portfolio(BaseModel):
    """Paper-trading-only portfolio state."""

    portfolio_id: str = "paper-default"
    base_currency: str = "INR"
    starting_capital: float = 1_000_000.0
    cash: float = 1_000_000.0
    holdings: list[Holding] = Field(default_factory=list)
    total_value: float = 1_000_000.0
    as_of: str
    price_basis: str = "unadjusted close"
    paper_trading_only: bool = True


class RiskLimits(BaseModel):
    """Deterministic portfolio risk limits."""

    max_position_pct: float = 25.0
    max_sector_pct: float = 40.0
    max_drawdown_pct: float = -8.0
    min_cash_pct: float = 10.0
    transaction_cost_pct: float = 0.1


class Order(BaseModel):
    """Paper trade order (whole shares only)."""

    ticker: str
    side: Literal["buy", "sell"]
    quantity: int | None = Field(default=None, ge=1)
    amount_inr: float | None = Field(default=None, gt=0.0)


class OrderCheck(BaseModel):
    """Result of deterministic limit checking on a paper order."""

    approved: bool
    adjusted_order: Order | None = None
    estimated_cost_inr: float = 0.0
    estimated_fee_inr: float = 0.0
    violations: list[str] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)
    paper_trading_only: bool = True


class HoldingImpact(BaseModel):
    """Per-holding impact under a stress scenario."""

    ticker: str
    sector: str
    weight_pct: float
    impact_pct: float
    pnl_inr: float


class StressResult(BaseModel):
    """Portfolio stress test result."""

    scenario_id: str
    name: str
    description: str
    assumptions: list[str] = Field(default_factory=list)
    portfolio_pnl_pct: float
    portfolio_pnl_inr: float
    per_holding_impact: list[HoldingImpact] = Field(default_factory=list)
    breaches_limit: bool


class CustomStressRequest(BaseModel):
    """Caller-supplied custom stress parameters."""

    market_pct: float = Field(default=0.0, ge=-50.0, le=50.0)
    rate_bps: int = Field(default=0, ge=-500, le=500)
    sector_overrides: dict[str, float] = Field(default_factory=dict)


class RiskMetrics(BaseModel):
    """Deterministic historical portfolio risk metrics."""

    volatility_annualized: float | None = None
    var_95_1d: float | None = None
    cvar_95_1d: float | None = None
    var_95_4w: float | None = None
    cvar_95_4w: float | None = None
    worst_4w_loss: float | None = None
    max_drawdown_hist: float | None = None
    correlation_matrix: dict[str, dict[str, float]] = Field(default_factory=dict)
    hhi: float = 0.0
    beta: float | None = None
    cash_pct: float = 100.0
    method_notes: list[str] = Field(default_factory=list)


class AllocationItem(BaseModel):
    """Proposed target weight and trade delta for one universe stock."""

    ticker: str
    sector: str
    current_weight_pct: float
    target_weight_pct: float
    tilt_factor: float
    shares_delta: int
    target_shares: int
    explanation: str


class AllocationProposal(BaseModel):
    """Illustrative paper allocation proposal."""

    use_forecasts: bool
    target_weights: dict[str, float] = Field(default_factory=dict)
    target_cash_pct: float
    items: list[AllocationItem] = Field(default_factory=list)
    trades: list[Order] = Field(default_factory=list)
    label: str = "Illustrative paper allocation for education, not investment advice."
    paper_trading_only: bool = True


class GuardAction(BaseModel):
    """De-risking trim proposed or taken by the drawdown guard."""

    ticker: str
    from_weight_pct: float
    to_weight_pct: float
    shares_trimmed: int
    reason: str


class RebalanceProposal(BaseModel):
    """Drawdown guard de-risking proposal."""

    triggered_by_stress: bool
    breached_scenarios: list[str] = Field(default_factory=list)
    actions: list[GuardAction] = Field(default_factory=list)
    target_cash_pct: float
    notes: list[str] = Field(default_factory=list)


class LimitStatus(BaseModel):
    """Compliance status for a single portfolio risk limit."""

    limit_name: str
    limit_value: float
    current_value: float
    compliant: bool
    detail: str


class RiskReport(BaseModel):
    """Complete deterministic portfolio risk report."""

    portfolio: Portfolio
    limits: RiskLimits
    metrics: RiskMetrics
    limit_status: list[LimitStatus] = Field(default_factory=list)
    stress_results: list[StressResult] = Field(default_factory=list)
    rebalance_proposal: RebalanceProposal | None = None
    actions_taken: list[str] = Field(default_factory=list)
    disclosures: list[str] = Field(
        default_factory=lambda: [
            "Paper trading only — no real money, no live brokerage connections.",
            "Educational research only, not SEBI-registered investment advice.",
            "Transaction cost of 0.1% per paper trade applied; prices are unadjusted daily closes.",
        ]
    )
    paper_trading_only: bool = True


class RebalanceRequest(BaseModel):
    """Request body for POST /api/portfolio/rebalance."""

    use_forecasts: bool = True
    apply: bool = False
