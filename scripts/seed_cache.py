"""Seed local disk cache for all universe tickers and the Nifty 50 benchmark."""

from __future__ import annotations

import sys

from app.data.providers.base import ProviderUnavailable
from app.data.service import MarketDataService
from app.data.universe import BENCHMARK_TICKER, get_universe


def main() -> int:
    """Fetch snapshots for all universe stocks + ^NSEI and print a summary table."""
    service = MarketDataService()
    tickers = [stock.ticker for stock in get_universe()] + [BENCHMARK_TICKER]

    rows: list[tuple[str, str, str, str, str, str, str]] = []
    had_failure = False

    for ticker in tickers:
        try:
            snap = service.get_snapshot(ticker, days=365)
            first_date = snap.bars[0].date if snap.bars else "-"
            last_date = snap.bars[-1].date if snap.bars else "-"
            last_5 = ", ".join(f"{b.date}:{b.close:.2f}" for b in snap.bars[-5:])
            rows.append(
                (
                    snap.ticker,
                    snap.source.value,
                    snap.history_source.value,
                    str(len(snap.bars)),
                    first_date,
                    last_date,
                    last_5,
                )
            )
        except ProviderUnavailable as exc:
            had_failure = True
            rows.append((ticker, "FAILED", "FAILED", "0", "-", "-", str(exc)))

    header = (
        "Ticker",
        "Source",
        "History Source",
        "Bars",
        "First Date",
        "Last Date",
        "Last 5 Dates & Closes",
    )
    col_widths = [
        max(len(header[i]), *(len(r[i]) for r in rows))
        for i in range(len(header))
    ]
    fmt = (
        f"{{:<{col_widths[0]}}}  "
        f"{{:<{col_widths[1]}}}  "
        f"{{:<{col_widths[2]}}}  "
        f"{{:>{col_widths[3]}}}  "
        f"{{:<{col_widths[4]}}}  "
        f"{{:<{col_widths[5]}}}  "
        f"{{:<{col_widths[6]}}}"
    )

    print(fmt.format(*header))
    print("  ".join("-" * w for w in col_widths))
    for row in rows:
        print(fmt.format(*row))

    return 1 if had_failure else 0


if __name__ == "__main__":
    sys.exit(main())
