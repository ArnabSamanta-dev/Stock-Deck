"""Walk-forward backtest of the deterministic quant heuristic over stored market history."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from app.analysis.forecast import compute_quant_probability
from app.data.features import compute_features
from app.data.service import MarketDataService
from app.data.universe import get_universe

DEFAULT_BACKTEST_OUT = Path("data/backtest/quant_latest.json")


def run_backtest(horizon_weeks: int = 4, step_days: int = 5, out_path: Path = DEFAULT_BACKTEST_OUT) -> None:
    horizon_bars = horizon_weeks * 5
    svc = MarketDataService()
    stocks = get_universe()

    total_samples = 0
    quant_brier_sum = 0.0
    base_brier_sum = 0.0
    quant_hits = 0
    per_ticker: dict[str, dict] = {}

    print(f"=== Walk-Forward Quant Heuristic Backtest (horizon={horizon_weeks}w / {horizon_bars} trading days) ===")
    print("Note: Evaluates the deterministic quant heuristic ONLY, using strictly past bars at each step.")

    for stock in stocks:
        md = svc.get_market_data(stock.ticker)
        s_bars = md.snapshot.bars
        b_bars = md.snapshot.benchmark_bars
        b_map = {b.date: b for b in b_bars}

        n = len(s_bars)
        t_samples = 0
        t_q_brier = 0.0
        t_b_brier = 0.0
        t_hits = 0

        # Need at least 65 bars of history for 12w features, plus horizon_bars ahead
        for i in range(65, n - horizon_bars, step_days):
            hist_s = s_bars[: i + 1]
            hist_b = [b_map[x.date] for x in hist_s if x.date in b_map]
            if len(hist_b) < 60:
                continue

            feat = compute_features(hist_s, hist_b, ticker=stock.ticker, benchmark="^NSEI")
            q_prob, _ = compute_quant_probability(feat)

            entry_date = s_bars[i].date
            exit_date = s_bars[i + horizon_bars].date
            if entry_date not in b_map or exit_date not in b_map:
                continue

            s_ret = (s_bars[i + horizon_bars].close - s_bars[i].close) / s_bars[i].close
            b_ret = (b_map[exit_date].close - b_map[entry_date].close) / b_map[entry_date].close
            actual = 1.0 if s_ret > b_ret else 0.0

            t_samples += 1
            t_q_brier += (q_prob - actual) ** 2
            t_b_brier += (0.5 - actual) ** 2
            if (q_prob >= 0.5 and actual == 1.0) or (q_prob < 0.5 and actual == 0.0):
                t_hits += 1

        if t_samples > 0:
            per_ticker[stock.ticker] = {
                "n": t_samples,
                "hit_rate": round(t_hits / t_samples, 4),
                "quant_brier": round(t_q_brier / t_samples, 4),
                "baseline_brier": round(t_b_brier / t_samples, 4),
            }
            print(
                f"  {stock.ticker:12s} | n={t_samples:2d} | hit_rate={t_hits/t_samples:.1%} | "
                f"quant_brier={t_q_brier/t_samples:.4f} vs const_0.5={t_b_brier/t_samples:.4f}"
            )
            total_samples += t_samples
            quant_brier_sum += t_q_brier
            base_brier_sum += t_b_brier
            quant_hits += t_hits
        else:
            per_ticker[stock.ticker] = {"n": 0, "hit_rate": None, "quant_brier": None, "baseline_brier": None}
            print(f"  {stock.ticker:12s} | n=0 (insufficient aligned history)")

    if total_samples > 0:
        qb = quant_brier_sum / total_samples
        bb = base_brier_sum / total_samples
        print(
            f"OVERALL (n={total_samples}) | hit_rate={quant_hits/total_samples:.1%} | "
            f"quant_brier={qb:.4f} vs const_0.5={bb:.4f} | delta={qb - bb:+.4f}"
        )
        print(
            "Honest note: ~1 year of daily bars yields a small overlapping sample; "
            "a near-zero or slightly positive Brier delta indicates no reliable out-of-sample edge over 0.5."
        )
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "horizon_weeks": horizon_weeks,
            "step_days": step_days,
            "n": total_samples,
            "hit_rate": round(quant_hits / total_samples, 4),
            "quant_brier": round(qb, 4),
            "baseline_brier": round(bb, 4),
            "brier_delta": round(qb - bb, 4),
            "windows_overlap_note": "Overlapping 20-trading-day windows stepped every 5 trading days over ~1 year of daily bars.",
            "per_ticker": per_ticker,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Walk-forward backtest of quant heuristic.")
    parser.add_argument("--horizon-weeks", type=int, default=4)
    args = parser.parse_args()
    run_backtest(horizon_weeks=args.horizon_weeks)


if __name__ == "__main__":
    main()
