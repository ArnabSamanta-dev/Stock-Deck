"""Deterministic stress-test suite: market shock, rate shocks, historical worst, combined, custom."""

from __future__ import annotations

import json
from pathlib import Path

from app.schemas.risk import (
    CustomStressRequest,
    HoldingImpact,
    Portfolio,
    RiskLimits,
    RiskMetrics,
    StressResult,
)

DEFAULT_PRICE_SENSITIVITY_PATH = Path("config/sector_price_sensitivity.json")


def load_sector_price_sensitivity(path: Path = DEFAULT_PRICE_SENSITIVITY_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _eval_shock(
    *,
    scenario_id: str,
    name: str,
    description: str,
    assumptions: list[str],
    portfolio: Portfolio,
    per_holding_pct: dict[str, float],
    limits: RiskLimits,
) -> StressResult:
    impacts: list[HoldingImpact] = []
    total_pnl_inr = 0.0
    total_val = portfolio.total_value if portfolio.total_value > 0 else 1.0

    for h in portfolio.holdings:
        imp_pct = round(per_holding_pct.get(h.ticker, 0.0), 4)
        pnl_inr = round(h.market_value * (imp_pct / 100.0), 2)
        total_pnl_inr += pnl_inr
        impacts.append(
            HoldingImpact(
                ticker=h.ticker,
                sector=h.sector,
                weight_pct=h.weight_pct,
                impact_pct=imp_pct,
                pnl_inr=pnl_inr,
            )
        )

    port_pnl_pct = round((total_pnl_inr / total_val) * 100.0, 2)
    return StressResult(
        scenario_id=scenario_id,
        name=name,
        description=description,
        assumptions=assumptions,
        portfolio_pnl_pct=port_pnl_pct,
        portfolio_pnl_inr=round(total_pnl_inr, 2),
        per_holding_impact=impacts,
        breaches_limit=port_pnl_pct < limits.max_drawdown_pct,
    )


def run_stress_tests(
    portfolio: Portfolio,
    metrics: RiskMetrics,
    betas: dict[str, float | None],
    limits: RiskLimits | None = None,
    custom: CustomStressRequest | None = None,
    sensitivity_path: Path = DEFAULT_PRICE_SENSITIVITY_PATH,
) -> list[StressResult]:
    """Run required stress scenarios plus optional custom shock against max_drawdown_pct."""
    lim = limits or RiskLimits()
    sens = load_sector_price_sensitivity(sensitivity_path)
    sectors_cfg = sens.get("sectors", {})
    sens_note = str(sens.get("_note", "Analyst assumption, not estimated from data."))

    results: list[StressResult] = []

    # 1. Market shock: Nifty -10% via holding beta
    mkt_pct_map = {h.ticker: -10.0 * float(betas.get(h.ticker) or 1.0) for h in portfolio.holdings}
    results.append(
        _eval_shock(
            scenario_id="market_minus_10",
            name="Market Shock (Nifty -10%)",
            description="Applies a -10% Nifty 50 shock scaled by each holding's historical beta.",
            assumptions=["Nifty 50 return = -10.0%", "Holding impact = -10.0% * beta (fallback beta=1.0)."],
            portfolio=portfolio,
            per_holding_pct=mkt_pct_map,
            limits=lim,
        )
    )

    # 2. Rate shock +50 bps & +100 bps
    def _rate_map(bps: int) -> dict[str, float]:
        out: dict[str, float] = {}
        for h in portfolio.holdings:
            base_50 = float(sectors_cfg.get(h.sector, {}).get("price_impact_per_50bps_hike", 0.0)) * 100.0
            out[h.ticker] = base_50 * (bps / 50.0)
        return out

    r50_map = _rate_map(50)
    results.append(
        _eval_shock(
            scenario_id="rate_plus_50bps",
            name="Rate Shock (+50 bps)",
            description="Applies +50 bps policy-rate sector price impacts.",
            assumptions=[sens_note, "Sector impacts per +50 bps: Banking -3.0%, Energy -1.5%, IT +0.5%, Pharma +0.5%."],
            portfolio=portfolio,
            per_holding_pct=r50_map,
            limits=lim,
        )
    )

    r100_map = _rate_map(100)
    results.append(
        _eval_shock(
            scenario_id="rate_plus_100bps",
            name="Rate Shock (+100 bps)",
            description="Applies +100 bps policy-rate sector price impacts (2x +50 bps scaling).",
            assumptions=[sens_note, "Linear 2x scaling of +50 bps sector assumptions."],
            portfolio=portfolio,
            per_holding_pct=r100_map,
            limits=lim,
        )
    )

    # 3. Historical worst 4-week window
    worst_4w = metrics.worst_4w_loss if metrics.worst_4w_loss is not None else 0.0
    invested_w = sum(h.weight_pct for h in portfolio.holdings) / 100.0
    scaled_per_holding = (worst_4w / invested_w) if invested_w > 0 else 0.0
    hist_map = {h.ticker: scaled_per_holding for h in portfolio.holdings}
    results.append(
        _eval_shock(
            scenario_id="historical_worst_4w",
            name="Historical Worst 4-Week Loss",
            description="Applies the worst rolling 4-week portfolio loss from ~1y history.",
            assumptions=[
                f"Worst 4-week historical portfolio window = {worst_4w:.2f}%.",
                "Cash earns 0% during shock.",
            ],
            portfolio=portfolio,
            per_holding_pct=hist_map,
            limits=lim,
        )
    )

    # 4. Combined: Market -10% + Rate +50 bps
    comb_map = {t: mkt_pct_map.get(t, 0.0) + r50_map.get(t, 0.0) for t in mkt_pct_map}
    results.append(
        _eval_shock(
            scenario_id="combined_market_rate",
            name="Combined Shock (Nifty -10% + Rate +50 bps)",
            description="Simultaneous -10% equity market drop and +50 bps rate hike.",
            assumptions=["Additive combination of Nifty -10% (beta-scaled) and +50 bps sector sensitivity."],
            portfolio=portfolio,
            per_holding_pct=comb_map,
            limits=lim,
        )
    )

    # 5. Custom shock
    if custom is not None:
        c_rate = _rate_map(custom.rate_bps)
        c_map: dict[str, float] = {}
        for h in portfolio.holdings:
            b = float(betas.get(h.ticker) or 1.0)
            sec_ov = custom.sector_overrides.get(h.sector)
            rate_part = sec_ov if sec_ov is not None else c_rate.get(h.ticker, 0.0)
            c_map[h.ticker] = (custom.market_pct * b) + rate_part
        results.append(
            _eval_shock(
                scenario_id="custom",
                name="Custom Stress Scenario",
                description=f"Custom shock: market {custom.market_pct:+.1f}%, rate {custom.rate_bps:+d} bps.",
                assumptions=[
                    f"Market shock: {custom.market_pct:+.1f}% (beta-scaled)",
                    f"Rate shock: {custom.rate_bps:+d} bps",
                    f"Sector overrides: {custom.sector_overrides or 'none'}",
                ],
                portfolio=portfolio,
                per_holding_pct=c_map,
                limits=lim,
            )
        )

    return results
