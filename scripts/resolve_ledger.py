"""Resolve matured forecasts in data/ledger/forecasts.jsonl and report Brier score & hit rate."""

from __future__ import annotations

from app.analysis.forecast import resolve_ledger_entries


def main() -> None:
    summary = resolve_ledger_entries()
    print("=== Forecast Ledger Resolution ===")
    print(f"Total entries   : {summary['total']}")
    print(f"Matured entries : {summary['matured']}")
    if summary["matured"] == 0:
        print("No forecasts have matured yet; Brier score and hit rate will populate after horizon_weeks elapse.")
    else:
        print(f"Brier score     : {summary['brier_score']:.4f}")
        print(f"Hit rate        : {summary['hit_rate']:.2%}")
        for d in summary["details"]:
            print(f"  - {d}")


if __name__ == "__main__":
    main()
