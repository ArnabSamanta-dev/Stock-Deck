"""Deterministic quantitative feature calculations from daily OHLCV bars."""

from __future__ import annotations

import math

from app.schemas.market import FeatureSet, PriceBar

# Trading-day approximations for 5-day NSE weeks and ~252 trading days/year.
TRADING_DAYS_1W = 5
TRADING_DAYS_4W = 20
TRADING_DAYS_12W = 60
TRADING_DAYS_PER_YEAR = 252
MIN_TREND_BARS = 200


def _trailing_return_pct(bars: list[PriceBar], lookback_days: int) -> float | None:
    """Return percentage change over `lookback_days` trading bars, or None if too short."""
    if len(bars) <= lookback_days:
        return None
    start_close = bars[-1 - lookback_days].close
    end_close = bars[-1].close
    if start_close <= 0:
        return None
    return round((end_close / start_close - 1.0) * 100.0, 4)


def _align_bars_by_date(
    bars: list[PriceBar],
    benchmark_bars: list[PriceBar],
) -> tuple[list[PriceBar], list[PriceBar]]:
    """Inner-join stock and benchmark bars on date, sorted ascending."""
    bench_map = {b.date: b for b in benchmark_bars}
    aligned_stock: list[PriceBar] = []
    aligned_bench: list[PriceBar] = []
    for bar in sorted(bars, key=lambda b: b.date):
        bench_bar = bench_map.get(bar.date)
        if bench_bar is not None:
            aligned_stock.append(bar)
            aligned_bench.append(bench_bar)
    return aligned_stock, aligned_bench


def _daily_returns_from_aligned(bars: list[PriceBar]) -> list[float]:
    """Compute simple daily returns from an already-ordered bar list."""
    rets: list[float] = []
    for idx in range(1, len(bars)):
        prev_close = bars[idx - 1].close
        curr_close = bars[idx].close
        if prev_close > 0:
            rets.append((curr_close / prev_close) - 1.0)
    return rets


def _annualized_volatility_pct(bars: list[PriceBar]) -> float | None:
    """Sample standard deviation of daily returns annualized by sqrt(252), in %."""
    rets = _daily_returns_from_aligned(bars)
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    variance = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return round(math.sqrt(variance) * math.sqrt(TRADING_DAYS_PER_YEAR) * 100.0, 4)


def _max_drawdown_pct(bars: list[PriceBar]) -> float | None:
    """Maximum peak-to-trough close drawdown over the bar window, in % (<= 0)."""
    if len(bars) < 2:
        return None
    peak = bars[0].close
    max_dd = 0.0
    for bar in bars:
        if bar.close > peak:
            peak = bar.close
        if peak > 0:
            dd = (bar.close / peak - 1.0) * 100.0
            if dd < max_dd:
                max_dd = dd
    return round(max_dd, 4)


def _beta_aligned(
    aligned_stock: list[PriceBar],
    aligned_bench: list[PriceBar],
) -> tuple[float | None, str | None]:
    """Compute OLS beta on date-aligned bars; returns (beta, reason_if_none)."""
    if len(aligned_stock) < 3:
        return None, f"Insufficient date-aligned bars ({len(aligned_stock)} < 3) for beta"

    xs: list[float] = []
    ys: list[float] = []
    for i in range(1, len(aligned_stock)):
        b_prev = aligned_bench[i - 1].close
        s_prev = aligned_stock[i - 1].close
        if b_prev > 0 and s_prev > 0:
            xs.append((aligned_bench[i].close / b_prev) - 1.0)
            ys.append((aligned_stock[i].close / s_prev) - 1.0)

    if len(xs) < 2:
        return None, f"Insufficient aligned return pairs ({len(xs)} < 2) for beta"

    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    var_x = sum((x - mean_x) ** 2 for x in xs)
    if var_x <= 0:
        return None, "Benchmark variance is zero over aligned window"

    cov_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return round(cov_xy / var_x, 4), None


def _moving_average(bars: list[PriceBar], window: int) -> float | None:
    """Simple moving average of the last `window` closes, or None if insufficient bars."""
    if len(bars) < window:
        return None
    closes = [b.close for b in bars[-window:]]
    return round(sum(closes) / window, 4)


def compute_features(
    bars: list[PriceBar],
    benchmark_bars: list[PriceBar],
    *,
    ticker: str,
    benchmark: str,
) -> FeatureSet:
    """Compute deterministic FeatureSet from sorted daily OHLCV bars."""
    reasons: dict[str, str] = {}
    n_bars = len(bars)

    ret_1w = _trailing_return_pct(bars, TRADING_DAYS_1W)
    if ret_1w is None:
        reasons["return_1w_pct"] = f"Insufficient bars ({n_bars} <= {TRADING_DAYS_1W})"

    ret_4w = _trailing_return_pct(bars, TRADING_DAYS_4W)
    if ret_4w is None:
        reasons["return_4w_pct"] = f"Insufficient bars ({n_bars} <= {TRADING_DAYS_4W})"

    ret_12w = _trailing_return_pct(bars, TRADING_DAYS_12W)
    if ret_12w is None:
        reasons["return_12w_pct"] = f"Insufficient bars ({n_bars} <= {TRADING_DAYS_12W})"

    vol = _annualized_volatility_pct(bars)
    if vol is None:
        reasons["annualized_volatility_pct"] = f"Insufficient bars ({n_bars} < 3) for volatility"

    mdd = _max_drawdown_pct(bars)
    if mdd is None:
        reasons["max_drawdown_pct"] = f"Insufficient bars ({n_bars} < 2) for drawdown"

    aligned_stock, aligned_bench = _align_bars_by_date(bars, benchmark_bars)
    n_aligned = len(aligned_stock)

    aligned_s_4w = _trailing_return_pct(aligned_stock, TRADING_DAYS_4W)
    aligned_b_4w = _trailing_return_pct(aligned_bench, TRADING_DAYS_4W)
    if aligned_s_4w is not None and aligned_b_4w is not None:
        rel_4w: float | None = round(aligned_s_4w - aligned_b_4w, 4)
    else:
        rel_4w = None
        reasons["relative_strength_4w_pct"] = (
            f"Insufficient date-aligned bars ({n_aligned} <= {TRADING_DAYS_4W})"
        )

    aligned_s_12w = _trailing_return_pct(aligned_stock, TRADING_DAYS_12W)
    aligned_b_12w = _trailing_return_pct(aligned_bench, TRADING_DAYS_12W)
    if aligned_s_12w is not None and aligned_b_12w is not None:
        rel_12w: float | None = round(aligned_s_12w - aligned_b_12w, 4)
    else:
        rel_12w = None
        reasons["relative_strength_12w_pct"] = (
            f"Insufficient date-aligned bars ({n_aligned} <= {TRADING_DAYS_12W})"
        )

    beta_val, beta_reason = _beta_aligned(aligned_stock, aligned_bench)
    if beta_reason is not None:
        reasons["beta"] = beta_reason

    ma_50 = _moving_average(bars, 50)
    if ma_50 is None:
        reasons["ma_50"] = f"Insufficient bars ({n_bars} < 50)"

    ma_200 = _moving_average(bars, MIN_TREND_BARS)
    if ma_200 is None:
        reasons["ma_200"] = f"Insufficient bars ({n_bars} < {MIN_TREND_BARS})"

    ma_trend: str | None = None
    if ma_50 is not None and ma_200 is not None:
        if ma_50 > ma_200:
            ma_trend = "bullish"
        elif ma_50 < ma_200:
            ma_trend = "bearish"
        else:
            ma_trend = "neutral"
    else:
        reasons["ma_trend"] = (
            f"Insufficient bars ({n_bars} < {MIN_TREND_BARS}) for 50/200-day MA trend"
        )

    return FeatureSet(
        ticker=ticker,
        benchmark=benchmark,
        bar_count=n_bars,
        aligned_bar_count=n_aligned,
        return_1w_pct=ret_1w,
        return_4w_pct=ret_4w,
        return_12w_pct=ret_12w,
        annualized_volatility_pct=vol,
        max_drawdown_pct=mdd,
        relative_strength_4w_pct=rel_4w,
        relative_strength_12w_pct=rel_12w,
        beta=beta_val,
        ma_50=ma_50,
        ma_200=ma_200,
        ma_trend=ma_trend,
        reasons=reasons,
    )
