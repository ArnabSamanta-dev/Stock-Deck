"""Deterministic calibrated forecast, sector rate sensitivity, and forecast ledger."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from app.config import get_settings
from app.data.universe import BENCHMARK_TICKER
from app.schemas.analysis import FactSheet, Forecast, ForecastComponents
from app.schemas.market import FeatureSet, MarketDataResponse

DEFAULT_SENSITIVITY_PATH = Path("config/sector_sensitivity.json")
DEFAULT_LEDGER_PATH = Path("data/ledger/forecasts.jsonl")
DEFAULT_BACKTEST_PATH = Path("data/backtest/quant_latest.json")


def direction_from_probability(p: float) -> tuple[Literal["outperform", "underperform", "neutral"], str]:
    """Unified direction band: >= 0.55 outperform, <= 0.45 underperform, else neutral."""
    if p >= 0.55:
        label = "Outperform tilt" if p > 0.60 else "Slight outperform tilt"
        return "outperform", label
    if p <= 0.45:
        label = "Underperform tilt" if p < 0.40 else "Slight underperform tilt"
        return "underperform", label
    return "neutral", "No meaningful edge (neutral)"


def load_calibration_notes(path: Path = DEFAULT_BACKTEST_PATH) -> str:
    """Read latest quant backtest and return plain-language calibration disclosure."""
    if not path.exists():
        return "no backtest available"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        n = data.get("n", 0)
        hr = data.get("hit_rate")
        qb = data.get("quant_brier")
        bb = data.get("baseline_brier")
        hr_str = f"{hr:.1%}" if isinstance(hr, (int, float)) else "n/a"
        return (
            f"The rule-based component has not shown predictive edge over a 50% baseline in a "
            f"limited, overlapping historical sample (n={n}, hit rate {hr_str}, Brier {qb} vs {bb}); "
            f"treat probabilities as weak signals, not predictions."
        )
    except Exception:
        return "no backtest available"


def load_sector_sensitivity(path: Path = DEFAULT_SENSITIVITY_PATH) -> dict:
    """Load analyst-assumed sector rate-sensitivity table."""
    return json.loads(path.read_text(encoding="utf-8"))


def compute_quant_probability(features: FeatureSet) -> tuple[float, list[str]]:
    """Transparent heuristic from deterministic market features, clamped to [0.40, 0.60].

    Formula (heuristic only, NOT a trained model):
      base = 0.50
      + clip(rs_4w / 100 * 0.4, -0.04, +0.04)
      + clip(rs_12w / 100 * 0.3, -0.04, +0.04)
      + (0.02 if 50d > 200d MA else -0.02 if 50d < 200d MA else 0.0)
      + (-0.01 if annualized_volatility > 35% else 0.0)
    Output clamped to [0.40, 0.60].
    """
    notes: list[str] = ["Quant component is a transparent heuristic (not a trained model), clamped to [0.40, 0.60]."]
    score = 0.50

    if features.relative_strength_4w_pct is not None:
        d4 = max(-0.04, min(0.04, (features.relative_strength_4w_pct / 100.0) * 0.4))
        score += d4
        notes.append(f"4w RS ({features.relative_strength_4w_pct:+.2f}%) -> {d4:+.4f}")

    if features.relative_strength_12w_pct is not None:
        d12 = max(-0.04, min(0.04, (features.relative_strength_12w_pct / 100.0) * 0.3))
        score += d12
        notes.append(f"12w RS ({features.relative_strength_12w_pct:+.2f}%) -> {d12:+.4f}")

    if features.ma_trend:
        low_flag = features.ma_trend.lower()
        if "above" in low_flag or "bullish" in low_flag:
            score += 0.02
            notes.append(f"MA trend ({features.ma_trend}) -> +0.0200")
        elif "below" in low_flag or "bearish" in low_flag:
            score -= 0.02
            notes.append(f"MA trend ({features.ma_trend}) -> -0.0200")

    if features.annualized_volatility_pct is not None and features.annualized_volatility_pct > 35.0:
        score -= 0.01
        notes.append(f"High volatility ({features.annualized_volatility_pct:.2f}% > 35%) -> -0.0100")

    clamped = round(max(0.40, min(0.60, score)), 4)
    return clamped, notes


def compute_calibrated_forecast(
    *,
    ticker: str,
    horizon_weeks: int,
    judge_probability: float | None,
    quant_probability: float,
    quant_notes: list[str],
    fact_sheet: FactSheet,
    market_data: MarketDataResponse,
) -> Forecast:
    """Combine judge + quant probabilities, clamp to [0.35, 0.65], and apply evidence shrink."""
    settings = get_settings()
    notes = list(quant_notes)

    if judge_probability is None:
        w_judge = 0.0
        w_quant = 1.0
        blended = quant_probability
        notes.append("Judge unavailable: using quant-only weight (w_judge=0.0, w_quant=1.0).")
    else:
        w_judge = float(settings.forecast_w_judge)
        w_quant = float(settings.forecast_w_quant)
        total_w = w_judge + w_quant
        if total_w <= 0:
            w_judge, w_quant = 0.5, 0.5
        else:
            w_judge = round(w_judge / total_w, 4)
            w_quant = round(w_quant / total_w, 4)
        blended = w_judge * judge_probability + w_quant * quant_probability
        notes.append(
            f"Blended {w_judge:.2f}*judge({judge_probability:.4f}) + "
            f"{w_quant:.2f}*quant({quant_probability:.4f}) = {blended:.4f}."
        )

    clamped = max(0.35, min(0.65, blended))
    if abs(clamped - blended) > 1e-6:
        notes.append(f"Clamped blended probability from {blended:.4f} to [{0.35}, {0.65}] -> {clamped:.4f}.")

    shrink = 1.0
    cov = fact_sheet.coverage_summary
    if not cov.get("has_tier1_company_results", False):
        shrink *= 0.7
        notes.append("No tier1 company results evidence: applied 0.7x shrink toward 0.50.")
    if cov.get("has_vendor_only_fundamentals", False):
        shrink *= 0.8
        notes.append("Vendor-only fundamentals: applied 0.8x shrink toward 0.50.")
    shrink = round(shrink, 4)

    final_prob = round(0.5 + (clamped - 0.5) * shrink, 4)
    direction, direction_label = direction_from_probability(final_prob)

    snap = market_data.snapshot
    ticker_price = snap.bars[-1].close if snap.bars else None
    bench_level = snap.benchmark_bars[-1].close if snap.benchmark_bars else None

    return Forecast(
        question=(
            f"Probability that {ticker}'s price return over the next {horizon_weeks} weeks "
            f"exceeds the Nifty 50 ({BENCHMARK_TICKER}) price return over the same period"
        ),
        final_probability=final_prob,
        direction=direction,
        direction_label=direction_label,
        components=ForecastComponents(
            judge_probability=judge_probability,
            quant_probability=quant_probability,
            weights={"judge": w_judge, "quant": w_quant},
            evidence_shrink_factor=shrink,
            final_probability=final_prob,
            clamp_range=(0.35, 0.65),
            notes=notes,
        ),
        horizon_weeks=horizon_weeks,
        issued_at=datetime.now(timezone.utc).isoformat(),
        benchmark_level_at_issue=bench_level,
        ticker_price_at_issue=ticker_price,
        price_basis="unadjusted price return, dividends ignored",
    )


def append_forecast_ledger(
    *,
    run_id: str,
    ticker: str,
    forecast: Forecast,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> Path:
    """Append a forecast record to the JSONL ledger."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": run_id,
        "ticker": ticker,
        "horizon_weeks": forecast.horizon_weeks,
        "probability": forecast.final_probability,
        "direction": forecast.direction,
        "ticker_price_at_issue": forecast.ticker_price_at_issue,
        "benchmark_level_at_issue": forecast.benchmark_level_at_issue,
        "issued_at": forecast.issued_at,
        "components": forecast.components.model_dump(),
    }
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return ledger_path


def resolve_ledger_entries(
    *,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    bars_by_ticker: dict[str, tuple[list, list]] | None = None,
) -> dict:
    """Resolve matured ledger entries and compute Brier score and hit rate."""
    if not ledger_path.exists():
        return {"total": 0, "matured": 0, "brier_score": None, "hit_rate": None, "details": []}

    entries = [
        json.loads(line)
        for line in ledger_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if bars_by_ticker is None:
        from app.data.service import MarketDataService

        svc = MarketDataService()
        bars_by_ticker = {}
        for ticker in {e["ticker"] for e in entries}:
            try:
                md = svc.get_market_data(ticker)
                bars_by_ticker[ticker] = (md.snapshot.bars, md.snapshot.benchmark_bars)
            except Exception:
                continue

    matured_details = []
    brier_sum = 0.0
    hits = 0

    for entry in entries:
        ticker = entry["ticker"]
        if ticker not in bars_by_ticker:
            continue
        s_bars, b_bars = bars_by_ticker[ticker]
        if not s_bars or not b_bars:
            continue

        issue_date = entry["issued_at"][:10]
        horizon_days = int(entry["horizon_weeks"]) * 7
        target_dt = datetime.fromisoformat(issue_date).timestamp() + horizon_days * 86400

        s_end = next((b for b in s_bars if datetime.fromisoformat(b.date).timestamp() >= target_dt), None)
        b_end = next((b for b in b_bars if datetime.fromisoformat(b.date).timestamp() >= target_dt), None)
        if s_end is None or b_end is None:
            continue

        p0 = entry.get("ticker_price_at_issue")
        b0 = entry.get("benchmark_level_at_issue")
        if not p0 or not b0:
            continue

        s_ret = (s_end.close - p0) / p0
        b_ret = (b_end.close - b0) / b0
        actual = 1.0 if s_ret > b_ret else 0.0
        prob = float(entry["probability"])
        brier_sum += (prob - actual) ** 2
        pred_outperform = prob >= 0.5
        if (pred_outperform and actual == 1.0) or (not pred_outperform and actual == 0.0):
            hits += 1
        matured_details.append(
            {
                "run_id": entry["run_id"],
                "ticker": ticker,
                "prob": prob,
                "actual": actual,
                "excess_return_pct": round((s_ret - b_ret) * 100.0, 2),
            }
        )

    matured = len(matured_details)
    return {
        "total": len(entries),
        "matured": matured,
        "brier_score": round(brier_sum / matured, 4) if matured else None,
        "hit_rate": round(hits / matured, 4) if matured else None,
        "details": matured_details,
    }
