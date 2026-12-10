"""Deterministic historical risk metrics from aligned daily return series."""

from __future__ import annotations

import math

from app.schemas.market import PriceBar
from app.schemas.risk import Portfolio, RiskMetrics


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, int(math.floor(q * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def _corr(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0.0 or dy == 0.0:
        return 0.0
    return round(num / (dx * dy), 4)


def compute_risk_metrics(
    portfolio: Portfolio,
    bars_by_ticker: dict[str, list[PriceBar]],
    benchmark_bars: list[PriceBar] | None = None,
    betas: dict[str, float | None] | None = None,
) -> RiskMetrics:
    """Compute historical VaR, CVaR, volatility, max drawdown, correlation, HHI, and beta."""
    total = portfolio.total_value if portfolio.total_value > 0 else 1.0
    cash_pct = round((portfolio.cash / total) * 100.0, 2)
    notes = [
        "Computed from ~1 year of unadjusted daily closes (inner-joined dates across held tickers).",
        "4-week VaR/CVaR and worst 4-week loss use overlapping 20-trading-day rolling windows.",
        "HHI is on a 0.0 to 1.0 scale (sum of squared holding weights).",
    ]

    if not portfolio.holdings:
        return RiskMetrics(
            volatility_annualized=0.0,
            var_95_1d=0.0,
            cvar_95_1d=0.0,
            var_95_4w=0.0,
            cvar_95_4w=0.0,
            worst_4w_loss=0.0,
            max_drawdown_hist=0.0,
            correlation_matrix={},
            hhi=0.0,
            beta=0.0,
            cash_pct=100.0,
            method_notes=notes + ["Portfolio is 100% cash; market risk metrics are 0.0."],
        )

    hhi = round(sum((h.weight_pct / 100.0) ** 2 for h in portfolio.holdings), 4)
    held_tickers = [h.ticker for h in portfolio.holdings]
    weights = {h.ticker: h.weight_pct / 100.0 for h in portfolio.holdings}

    # Align dates across all held tickers
    price_maps: dict[str, dict[str, float]] = {}
    common_dates: set[str] | None = None
    for t in held_tickers:
        t_bars = bars_by_ticker.get(t, [])
        pm = {b.date: b.close for b in t_bars if b.close > 0}
        price_maps[t] = pm
        common_dates = set(pm.keys()) if common_dates is None else (common_dates & set(pm.keys()))

    dates = sorted(common_dates) if common_dates else []
    if len(dates) < 3:
        return RiskMetrics(
            hhi=hhi,
            cash_pct=cash_pct,
            method_notes=notes + ["Insufficient aligned history (<3 dates) for return-based metrics."],
        )

    asset_rets: dict[str, list[float]] = {t: [] for t in held_tickers}
    port_rets: list[float] = []
    for i in range(1, len(dates)):
        d_prev, d_curr = dates[i - 1], dates[i]
        p_r = 0.0
        for t in held_tickers:
            r = (price_maps[t][d_curr] - price_maps[t][d_prev]) / price_maps[t][d_prev]
            asset_rets[t].append(r)
            p_r += weights[t] * r
        port_rets.append(p_r)

    n = len(port_rets)
    mean_r = sum(port_rets) / n
    var_r = sum((r - mean_r) ** 2 for r in port_rets) / max(1, n - 1)
    ann_vol = round(math.sqrt(var_r) * math.sqrt(252.0) * 100.0, 2)

    sorted_1d = sorted(port_rets)
    var95_1d = _quantile(sorted_1d, 0.05)
    tail_1d = [r for r in sorted_1d if r <= var95_1d]
    cvar95_1d = sum(tail_1d) / len(tail_1d) if tail_1d else var95_1d

    # Historical portfolio drawdown
    cum = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in port_rets:
        cum *= 1.0 + r
        if cum > peak:
            peak = cum
        dd = (cum - peak) / peak
        if dd < max_dd:
            max_dd = dd

    # 4-week (20-trading-day) overlapping windows
    win_4w: list[float] = []
    if n >= 20:
        for i in range(0, n - 19):
            w_cum = 1.0
            for r in port_rets[i : i + 20]:
                w_cum *= 1.0 + r
            win_4w.append(w_cum - 1.0)
    sorted_4w = sorted(win_4w)
    var95_4w = _quantile(sorted_4w, 0.05) if sorted_4w else None
    tail_4w = [r for r in sorted_4w if r <= var95_4w] if var95_4w is not None else []
    cvar95_4w = (sum(tail_4w) / len(tail_4w)) if tail_4w else var95_4w
    worst_4w = sorted_4w[0] if sorted_4w else None

    corr_matrix: dict[str, dict[str, float]] = {}
    for t1 in held_tickers:
        corr_matrix[t1] = {t2: (1.0 if t1 == t2 else _corr(asset_rets[t1], asset_rets[t2])) for t2 in held_tickers}

    port_beta: float | None = None
    if betas:
        known = [(weights[t], betas[t]) for t in held_tickers if betas.get(t) is not None]
        if known:
            port_beta = round(sum(w * float(b) for w, b in known), 4)
    elif benchmark_bars:
        b_map = {b.date: b.close for b in benchmark_bars if b.close > 0}
        b_rets: list[float] = []
        aligned_p: list[float] = []
        for i in range(1, len(dates)):
            d0, d1 = dates[i - 1], dates[i]
            if d0 in b_map and d1 in b_map:
                b_rets.append((b_map[d1] - b_map[d0]) / b_map[d0])
                aligned_p.append(port_rets[i - 1])
        if len(b_rets) >= 5:
            mb = sum(b_rets) / len(b_rets)
            mp = sum(aligned_p) / len(aligned_p)
            cov = sum((p - mp) * (b - mb) for p, b in zip(aligned_p, b_rets))
            var_b = sum((b - mb) ** 2 for b in b_rets)
            if var_b > 0:
                port_beta = round(cov / var_b, 4)

    return RiskMetrics(
        volatility_annualized=ann_vol,
        var_95_1d=round(var95_1d * 100.0, 2),
        cvar_95_1d=round(cvar95_1d * 100.0, 2),
        var_95_4w=round(var95_4w * 100.0, 2) if var95_4w is not None else None,
        cvar_95_4w=round(cvar95_4w * 100.0, 2) if cvar95_4w is not None else None,
        worst_4w_loss=round(worst_4w * 100.0, 2) if worst_4w is not None else None,
        max_drawdown_hist=round(max_dd * 100.0, 2),
        correlation_matrix=corr_matrix,
        hhi=hhi,
        beta=port_beta,
        cash_pct=cash_pct,
        method_notes=notes,
    )
