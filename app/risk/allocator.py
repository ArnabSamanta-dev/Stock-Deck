"""Deterministic inverse-volatility + forecast-tilted paper portfolio allocator."""

from __future__ import annotations

import math

from app.data.universe import get_universe
from app.schemas.market import FeatureSet
from app.schemas.risk import AllocationItem, AllocationProposal, Order, Portfolio, RiskLimits


def propose_allocation(
    portfolio: Portfolio,
    forecasts: dict[str, float],
    features: dict[str, FeatureSet],
    prices: dict[str, float],
    limits: RiskLimits | None = None,
    *,
    use_forecasts: bool = True,
    tilt_k: float = 1.0,
) -> AllocationProposal:
    """Compute illustrative target weights & whole-share paper trades from inverse-vol + forecasts."""
    lim = limits or RiskLimits()
    stocks = get_universe()
    investable_pct = max(0.0, 100.0 - lim.min_cash_pct)

    # 1. Inverse-volatility base weights
    inv_vols: dict[str, float] = {}
    for s in stocks:
        f = features.get(s.ticker)
        vol = f.annualized_volatility_pct if (f and f.annualized_volatility_pct and f.annualized_volatility_pct > 0) else 25.0
        inv_vols[s.ticker] = 1.0 / vol

    sum_inv = sum(inv_vols.values()) or 1.0
    base_weights = {t: (v / sum_inv) * investable_pct for t, v in inv_vols.items()}

    # 2. Forecast tilt: (1 + k * (p - 0.5) / 0.15) clamped to [0.5, 1.5]
    tilts: dict[str, float] = {}
    tilted_raw: dict[str, float] = {}
    for s in stocks:
        p = forecasts.get(s.ticker, 0.50) if use_forecasts else 0.50
        tilt = 1.0 + tilt_k * (p - 0.5) / 0.15 if use_forecasts else 1.0
        tilt = round(max(0.5, min(1.5, tilt)), 4)
        tilts[s.ticker] = tilt
        tilted_raw[s.ticker] = base_weights[s.ticker] * tilt

    sum_tilted = sum(tilted_raw.values()) or 1.0
    weights = {t: (v / sum_tilted) * investable_pct for t, v in tilted_raw.items()}

    # 3. Enforce position & sector caps; leftover goes to cash
    for _ in range(5):
        excess = 0.0
        uncapped: list[str] = []
        for s in stocks:
            t = s.ticker
            if weights[t] > lim.max_position_pct:
                excess += weights[t] - lim.max_position_pct
                weights[t] = lim.max_position_pct
            elif weights[t] < lim.max_position_pct - 1e-6:
                uncapped.append(t)
        if excess > 1e-6 and uncapped:
            add_each = excess / len(uncapped)
            for t in uncapped:
                room = lim.max_position_pct - weights[t]
                weights[t] += min(room, add_each)
        else:
            break

    # Sector cap enforcement
    sector_totals: dict[str, float] = {}
    for s in stocks:
        sector_totals[s.sector] = sector_totals.get(s.sector, 0.0) + weights[s.ticker]
    for sec, sec_w in sector_totals.items():
        if sec_w > lim.max_sector_pct and sec_w > 0:
            scale = lim.max_sector_pct / sec_w
            for s in stocks:
                if s.sector == sec:
                    weights[s.ticker] *= scale

    weights = {t: round(w, 2) for t, w in weights.items()}
    total_val = portfolio.total_value if portfolio.total_value > 0 else portfolio.cash
    holdings_map = {h.ticker: h for h in portfolio.holdings}

    items: list[AllocationItem] = []
    trades: list[Order] = []
    invested_pct = 0.0

    for s in stocks:
        t = s.ticker
        px = prices.get(t, 0.0)
        cur_h = holdings_map.get(t)
        cur_qty = cur_h.quantity if cur_h else 0
        cur_w = cur_h.weight_pct if cur_h else 0.0
        tgt_w = weights[t]
        tgt_shares = int(math.floor((total_val * (tgt_w / 100.0)) / px)) if px > 0 else cur_qty
        actual_tgt_w = round(((tgt_shares * px) / total_val) * 100.0, 2) if (total_val > 0 and px > 0) else 0.0
        invested_pct += actual_tgt_w
        delta = tgt_shares - cur_qty

        if delta > 0:
            trades.append(Order(ticker=t, side="buy", quantity=delta))
        elif delta < 0:
            trades.append(Order(ticker=t, side="sell", quantity=abs(delta)))

        p_val = forecasts.get(t, 0.50)
        expl = (
            f"Inverse-vol base={base_weights[t]:.1f}%, forecast p={p_val:.4f} (tilt {tilts[t]:.2f}x) -> "
            f"target {actual_tgt_w:.1f}% ({tgt_shares} shares)."
            if use_forecasts
            else f"Pure inverse-vol baseline (no forecast tilt) -> target {actual_tgt_w:.1f}% ({tgt_shares} shares)."
        )
        items.append(
            AllocationItem(
                ticker=t,
                sector=s.sector,
                current_weight_pct=cur_w,
                target_weight_pct=actual_tgt_w,
                tilt_factor=tilts[t],
                shares_delta=delta,
                target_shares=tgt_shares,
                explanation=expl,
            )
        )

    target_cash_pct = round(max(0.0, 100.0 - invested_pct), 2)
    return AllocationProposal(
        use_forecasts=use_forecasts,
        target_weights={it.ticker: it.target_weight_pct for it in items},
        target_cash_pct=target_cash_pct,
        items=items,
        trades=trades,
    )
