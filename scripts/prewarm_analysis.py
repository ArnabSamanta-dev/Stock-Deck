"""Pre-warm the Phase 3 analysis cache for all four universe tickers at 4-week horizon."""

from __future__ import annotations

from app.analysis.engine import AnalysisEngine
from app.data.universe import get_universe
from app.schemas.analysis import AnalysisRequest


def main() -> None:
    engine = AnalysisEngine()
    print("=== Pre-warming Analysis Cache (4-week horizon) ===")
    for stock in get_universe():
        report = engine.run_analysis(AnalysisRequest(ticker=stock.ticker, horizon_weeks=4, use_cache=True))
        print(
            f"  {stock.ticker:12s} | dir={report.forecast.direction:12s} | "
            f"prob={report.forecast.final_probability:.4f} | "
            f"cache={report.from_cache} | calls={report.llm_summary.get('calls_this_run')} | "
            f"degraded={report.degraded_mode.active} | wall={report.timings.get('total_ms')} ms"
        )


if __name__ == "__main__":
    main()
