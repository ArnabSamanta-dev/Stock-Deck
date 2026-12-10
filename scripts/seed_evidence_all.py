"""Seed all evidence: official RBI/NSE excerpts, yfinance vendor fundamentals, and inbox docs."""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

import yfinance as yf

from app.data.universe import get_universe
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceStore
from scripts.ingest_evidence_inbox import ingest_inbox
from scripts.seed_evidence import main as seed_official_main

_FUNDAMENTAL_METRICS: tuple[tuple[str, str], ...] = (
    ("revenueGrowth", "Revenue growth (YoY)"),
    ("profitMargins", "Profit margin"),
    ("operatingMargins", "Operating margin"),
    ("returnOnEquity", "Return on equity (ROE)"),
    ("debtToEquity", "Debt-to-equity ratio"),
    ("trailingPE", "Trailing P/E ratio"),
    ("forwardPE", "Forward P/E ratio"),
    ("marketCap", "Market capitalization"),
    ("dividendYield", "Dividend yield"),
)


def seed_vendor_fundamentals(store: EvidenceStore | None = None) -> tuple[int, list[str]]:
    """Fetch best-effort yfinance fundamentals as tier3_vendor evidence."""
    target_store = store or EvidenceStore()
    now = datetime.now(timezone.utc).isoformat()
    today = now[:10]
    seeded_count = 0
    errors: list[str] = []

    for stock in get_universe():
        try:
            tk = yf.Ticker(stock.ticker)
            info = tk.info or {}
        except Exception as exc:
            errors.append(f"{stock.ticker}: yfinance info failed ({type(exc).__name__})")
            continue

        doc_id = f"vendor_yfinance_{stock.nse_symbol.lower()}"
        passages: list[EvidencePassage] = []
        cursor = 0

        for key, label in _FUNDAMENTAL_METRICS:
            val = info.get(key)
            if val is None:
                continue
            text = f"{stock.ticker} {label}: {val} (Yahoo Finance via yfinance, unofficial)."
            passages.append(
                EvidencePassage(
                    doc_id=doc_id,
                    passage_id=key,
                    text=text,
                    char_span=(cursor, cursor + len(text)),
                )
            )
            cursor += len(text) + 1

        low52 = info.get("fiftyTwoWeekLow")
        high52 = info.get("fiftyTwoWeekHigh")
        if low52 is not None and high52 is not None:
            text = f"{stock.ticker} 52-week range: {low52} - {high52} (Yahoo Finance via yfinance, unofficial)."
            passages.append(
                EvidencePassage(
                    doc_id=doc_id,
                    passage_id="fiftyTwoWeekRange",
                    text=text,
                    char_span=(cursor, cursor + len(text)),
                )
            )
            cursor += len(text) + 1

        # Best-effort latest quarterly revenue & net income
        try:
            q_inc = tk.quarterly_income_stmt
            if q_inc is not None and not q_inc.empty:
                latest_col = q_inc.columns[0]
                col_date = latest_col.strftime("%Y-%m-%d") if hasattr(latest_col, "strftime") else str(latest_col)[:10]
                for row_name, pid in (("Total Revenue", "latestQuarterRevenue"), ("Net Income", "latestQuarterNetIncome")):
                    if row_name in q_inc.index:
                        v = q_inc.loc[row_name, latest_col]
                        if v == v:  # not NaN
                            text = f"{stock.ticker} {row_name} (quarter {col_date}): {float(v):,.0f} (Yahoo Finance via yfinance)."
                            passages.append(
                                EvidencePassage(
                                    doc_id=doc_id,
                                    passage_id=pid,
                                    text=text,
                                    char_span=(cursor, cursor + len(text)),
                                )
                            )
                            cursor += len(text) + 1
        except Exception:
            pass

        if not passages:
            errors.append(f"{stock.ticker}: no vendor fundamental metrics returned")
            continue

        doc = EvidenceDoc(
            doc_id=doc_id,
            title=f"Vendor Fundamentals — {stock.ticker}",
            url=f"https://finance.yahoo.com/quote/{stock.ticker}",
            publisher="Yahoo Finance via yfinance (unofficial)",
            tier="tier3_vendor",
            retrieved_at=now,
            published_at=today,
            ticker=stock.ticker,
            source_type="vendor_fundamental_data",
        )
        target_store.save_bundle(doc, passages)
        seeded_count += 1

    return seeded_count, errors


def main() -> int:
    print(">>> Step 1/3: Official RBI & NSE excerpts")
    seed_official_main()

    store = EvidenceStore()
    print("\n>>> Step 2/3: Vendor fundamentals (yfinance, tier3_vendor)")
    v_count, v_errs = seed_vendor_fundamentals(store)
    print(f"Seeded vendor fundamental docs: {v_count}")
    for err in v_errs:
        print(f"  - WARNING: {err}")

    print("\n>>> Step 3/3: Evidence inbox ingestion")
    inbox_res = ingest_inbox(store=store)
    print(f"Ingested inbox files: {len(inbox_res['files_processed'])}")
    for p in inbox_res["problems"]:
        print(f"  - NOTE: {p}")

    # Summary totals per source_type and per ticker
    store.reload()
    by_source_type: Counter[str] = Counter()
    by_ticker: defaultdict[str, int] = defaultdict(int)
    universe_tickers = [s.ticker for s in get_universe()]

    for bundle in store.list_bundles():
        n_p = len(bundle.passages)
        by_source_type[bundle.doc.source_type] += n_p
        tk = bundle.doc.ticker
        if not tk:
            for ut in universe_tickers:
                sym = ut.removesuffix(".NS").lower()
                if sym in bundle.doc.doc_id.lower() or ut in bundle.doc.doc_id:
                    tk = ut
                    break
        by_ticker[tk or "MACRO_OR_BENCHMARK"] += n_p

    print("\n=== Total Passages by source_type ===")
    for stype, cnt in sorted(by_source_type.items()):
        print(f"  - {stype}: {cnt}")

    print("\n=== Total Passages by ticker ===")
    for tk, cnt in sorted(by_ticker.items()):
        print(f"  - {tk}: {cnt}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
