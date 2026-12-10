"""Deterministic drawdown guard: scales risky weights down until stress tests pass."""

from __future__ import annotations

import math
from pathlib import Path

from app.risk.portfolio import (
    DEFAULT_PORTFOLIO_PATH,
    DEFAULT_TRADES_LOG_PATH,
    append_paper_trade_log,
    apply_paper_order,
    recompute_portfolio_weights,
)
from app.risk.stress import DEFAULT_PRICE_SENSITIVITY_PATH, run_stress_tests
from app.schemas.risk import (
    GuardAction,
    Order,
    Portfolio,
    RebalanceProposal,
    RiskLimits,
    RiskMetrics,
    StressResult,
)


def evaluate_drawdown_guard(
    portfolio: Portfolio,
    stress_results: list[StressResult],
    metrics: RiskMetrics,
    betas: dict[str, float | None],
    limits: RiskLimits | None = None,
    *,
    auto_apply: bool = False,
    portfolio_path: Path = DEFAULT_PORTFOLIO_PATH,
    trades_log_path: Path = DEFAULT_TRADES_LOG_PATH,
    sensitivity_path: Path = DEFAULT_PRICE_SENSITIVITY_PATH,
) -> tuple[Portfolio, RebalanceProposal, list[str]]:
    """If any required stress scenario breaches max_drawdown_pct, propose or apply proportional trims."""
    lim = limits or RiskLimits()
    required = [s for s in stress_results if s.scenario_id != "custom"]
    breached = [s.scenario_id for s in required if s.breaches_limit]

    total_val = portfolio.total_value if portfolio.total_value > 0 else 1.0
    curr_cash_pct = round((portfolio.cash / total_val) * 100.0, 2)

    if not breached or not portfolio.holdings:
        return (
            portfolio,
            RebalanceProposal(
                triggered_by_stress=False,
                breached_scenarios=[],
                actions=[],
                target_cash_pct=curr_cash_pct,
                notes=["All required stress scenarios are within the drawdown limit."],
            ),
            [],
        )

    # Scale risky weights down in 5% steps until compliant or no risky shares remain
    working = portfolio.model_copy(deep=True)
    notes: list[str] = [
        f"Stress breach detected in: {', '.join(breached)} (limit {lim.max_drawdown_pct:.1f}%)."
    ]
    actions_taken: list[str] = []

    for step in range(1, 21):
        scale = max(0.0, 1.0 - 0.05 * step)
        cand = portfolio.model_copy(deep=True)
        raised_cash = 0.0
        for h in cand.holdings:
            new_qty = int(math.floor(h.quantity * scale))
            sold = h.quantity - new_qty
            if sold > 0:
                raised_cash += sold * h.current_price
                h.quantity = new_qty
        cand.cash = round(cand.cash + raised_cash, 2)
        cand = recompute_portfolio_weights(cand)
        cand_stress = [
            s
            for s in run_stress_tests(
                cand, metrics, betas, limits=lim, sensitivity_path=sensitivity_path
            )
            if s.scenario_id != "custom"
        ]
        if not any(s.breaches_limit for s in cand_stress) or not cand.holdings:
            working = cand
            break
    else:
        notes.append("Reached maximum trim steps; remaining risk cannot be reduced further without full liquidation.")

    orig_map = {h.ticker: h for h in portfolio.holdings}
    new_map = {h.ticker: h for h in working.holdings}
    guard_actions: list[GuardAction] = []

    for ticker, orig_h in orig_map.items():
        new_h = new_map.get(ticker)
        new_qty = new_h.quantity if new_h else 0
        new_w = new_h.weight_pct if new_h else 0.0
        trimmed = orig_h.quantity - new_qty
        if trimmed > 0:
            guard_actions.append(
                GuardAction(
                    ticker=ticker,
                    from_weight_pct=orig_h.weight_pct,
                    to_weight_pct=new_w,
                    shares_trimmed=trimmed,
                    reason=f"Proportional de-risking trim due to stress breach ({', '.join(breached)}).",
                )
            )

    final_portfolio = portfolio
    if auto_apply and guard_actions:
        cur = portfolio
        for ga in guard_actions:
            px = orig_map[ga.ticker].current_price
            cur, fee = apply_paper_order(
                cur,
                Order(ticker=ga.ticker, side="sell", quantity=ga.shares_trimmed),
                price=px,
                limits=lim,
                portfolio_path=portfolio_path,
                trades_log_path=trades_log_path,
                persist=True,
            )
            msg = (
                f"Guard trimmed {ga.shares_trimmed} shares of {ga.ticker} "
                f"({ga.from_weight_pct:.1f}% -> {ga.to_weight_pct:.1f}%, fee INR {fee:.2f})."
            )
            actions_taken.append(msg)
        append_paper_trade_log(
            {"action": "drawdown_guard_rebalance", "breached": breached, "actions": actions_taken},
            trades_log_path,
        )
        final_portfolio = cur

    target_cash_pct = round((working.cash / (working.total_value or 1.0)) * 100.0, 2)
    proposal = RebalanceProposal(
        triggered_by_stress=True,
        breached_scenarios=breached,
        actions=guard_actions,
        target_cash_pct=target_cash_pct,
        notes=notes,
    )
    return final_portfolio, proposal, actions_taken
