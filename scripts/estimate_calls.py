"""Estimate FAST and STRONG LLM calls for a screen + verify run (cold vs warm cache)."""

from __future__ import annotations

import argparse
import sys

from app.config import get_settings
from app.data.universe import get_universe
from app.llm.client import get_llm_client


def main() -> int:
    parser = argparse.ArgumentParser(description="Estimate LLM calls for a promptwaves run.")
    parser.add_argument(
        "--items",
        type=int,
        default=3,
        help="Typical number of non-rejected feed items per run (default: 3).",
    )
    parser.add_argument(
        "--claims-per-item",
        type=int,
        default=2,
        help="Average verifiable non-policy claims per item (default: 2).",
    )
    args = parser.parse_args()

    n_tickers = len(get_universe())
    n_items = max(1, args.items)
    claims_per_item = max(1, args.claims_per_item)

    # Screen: 1 FAST call per non-rejected item (deduplicated within batch)
    cold_fast = n_items
    # Verify: up to claims_per_item STRONG calls per item (numeric policy-rate claims skip LLM)
    cold_strong = n_items * claims_per_item
    warm_fast = 0
    warm_strong = 0

    settings = get_settings()
    stats = get_llm_client().get_stats()
    usable = stats.get("usable_models", [])
    budgets = stats.get("daily_budgets", {})

    # Estimate remaining runs from configured budgets (or default soft budgets if model budget=0)
    strong_remaining = 0
    fast_remaining = 0
    for m in usable:
        b = budgets.get(m, {})
        rem = b.get("remaining")
        if rem is None:
            used = stats.get("calls_today_by_model", {}).get(m, 0)
            default_cap = (
                settings.llm_fast_call_budget
                if "lite" in m.lower()
                else settings.llm_strong_call_budget
            )
            rem = max(0, default_cap - used)
        if "lite" in m.lower():
            fast_remaining += rem
        else:
            strong_remaining += rem

    cold_runs_possible = (
        min(fast_remaining // max(1, cold_fast), strong_remaining // max(1, cold_strong))
        if usable
        else 0
    )

    print("=== promptwaves LLM Call Estimate ===")
    print(f"Universe tickers     : {n_tickers}")
    print(f"Feed items per run   : {n_items} (avg {claims_per_item} LLM-verified claims/item)")
    print(f"Cold cache calls     : FAST={cold_fast}, STRONG={cold_strong} (total={cold_fast + cold_strong})")
    print(f"Warm cache calls     : FAST={warm_fast}, STRONG={warm_strong} (total=0)")
    print(f"Usable models now    : {usable}")
    print(
        f"Estimated cold runs  : ~{cold_runs_possible} runs remaining today "
        f"(warm-cache demo runs: unlimited via disk cache)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
