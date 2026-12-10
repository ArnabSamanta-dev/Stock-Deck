"""Deterministic FactSheet builder: collects verbatim store/market facts and explicit gaps."""

from __future__ import annotations

import hashlib
import json

from app.data.universe import BENCHMARK_TICKER, get_universe_stock
from app.evidence.store import EvidenceStore, get_evidence_store
from app.schemas.analysis import Fact, FactSheet
from app.schemas.feed import ClaimVerification, ClaimVerdict, ExtractedClaim
from app.schemas.market import MarketDataResponse

MAX_FACT_SHEET_FACTS = 30


def _market_source_url(source_name: str) -> str:
    if source_name == "nse_mcp":
        return "https://mcp.nseindia.in/bhavcopy/cm/mcp"
    if source_name == "yfinance":
        return "https://finance.yahoo.com"
    return "local://data/cache"


def _add_fact(facts: list[Fact], seen_ids: set[str], fact: Fact) -> None:
    if fact.fact_id in seen_ids:
        return
    seen_ids.add(fact.fact_id)
    facts.append(fact)


def build_fact_sheet(
    *,
    ticker: str,
    market_data: MarketDataResponse,
    evidence_store: EvidenceStore | None = None,
    usable_claims: list[ExtractedClaim] | None = None,
    verifications: list[ClaimVerification] | None = None,
    max_facts: int = MAX_FACT_SHEET_FACTS,
) -> FactSheet:
    """Build a deterministic, capped FactSheet from trusted market data and EvidenceStore only."""
    store = evidence_store or get_evidence_store()
    stock = get_universe_stock(ticker)
    canonical_ticker = stock.ticker if stock else ticker.upper()
    sector = stock.sector if stock else market_data.snapshot.sector

    snap = market_data.snapshot
    feat = market_data.features
    latest_date = snap.bars[-1].date if snap.bars else snap.fetched_at[:10]
    as_of = snap.quote.as_of if snap.quote else latest_date
    hist_src = snap.history_source.value
    hist_url = _market_source_url(hist_src)

    facts: list[Fact] = []
    seen_ids: set[str] = set()

    # 1. Market facts (stock)
    if snap.bars:
        latest_bar = snap.bars[-1]
        _add_fact(
            facts,
            seen_ids,
            Fact(
                fact_id=f"market:{canonical_ticker}:{latest_bar.date}:close",
                text=(
                    f"{canonical_ticker} latest daily close on {latest_bar.date} is INR {latest_bar.close:.2f} "
                    f"(volume {latest_bar.volume:,}; source={hist_src}, unadjusted prices)."
                ),
                publisher=f"NSE / {hist_src}",
                tier="tier1_official",
                source_type="market_data",
                url=hist_url,
                retrieved_at=snap.fetched_at,
                as_of=as_of,
            ),
        )

    metric_specs: list[tuple[str, str]] = []
    if feat.return_1w_pct is not None:
        metric_specs.append(("return_1w", f"{canonical_ticker} 1-week (5 trading days) return is {feat.return_1w_pct:+.2f}%."))
    if feat.return_4w_pct is not None:
        metric_specs.append(("return_4w", f"{canonical_ticker} 4-week (20 trading days) return is {feat.return_4w_pct:+.2f}%."))
    if feat.return_12w_pct is not None:
        metric_specs.append(("return_12w", f"{canonical_ticker} 12-week (60 trading days) return is {feat.return_12w_pct:+.2f}%."))
    if feat.annualized_volatility_pct is not None:
        metric_specs.append(("volatility", f"{canonical_ticker} annualized volatility is {feat.annualized_volatility_pct:.2f}%."))
    if feat.max_drawdown_pct is not None:
        metric_specs.append(("max_drawdown", f"{canonical_ticker} max drawdown over window is {feat.max_drawdown_pct:.2f}%."))
    if feat.relative_strength_4w_pct is not None:
        metric_specs.append(("rel_strength_4w", f"{canonical_ticker} 4-week relative strength vs {BENCHMARK_TICKER} is {feat.relative_strength_4w_pct:+.2f}%."))
    if feat.relative_strength_12w_pct is not None:
        metric_specs.append(("rel_strength_12w", f"{canonical_ticker} 12-week relative strength vs {BENCHMARK_TICKER} is {feat.relative_strength_12w_pct:+.2f}%."))
    if feat.beta is not None:
        metric_specs.append(("beta", f"{canonical_ticker} beta vs {BENCHMARK_TICKER} is {feat.beta:.2f}."))
    if feat.ma_trend is not None:
        metric_specs.append(("trend_50_200", f"{canonical_ticker} 50-day vs 200-day moving average trend is {feat.ma_trend}."))

    for metric_key, metric_text in metric_specs:
        _add_fact(
            facts,
            seen_ids,
            Fact(
                fact_id=f"market:{canonical_ticker}:{latest_date}:{metric_key}",
                text=metric_text,
                publisher=f"NSE / {hist_src}",
                tier="tier1_official",
                source_type="market_data",
                url=hist_url,
                retrieved_at=snap.fetched_at,
                as_of=as_of,
            ),
        )

    # 2. Benchmark fact (^NSEI)
    if snap.benchmark_bars:
        b_bar = snap.benchmark_bars[-1]
        _add_fact(
            facts,
            seen_ids,
            Fact(
                fact_id=f"market:{BENCHMARK_TICKER}:{b_bar.date}:close",
                text=f"Benchmark {BENCHMARK_TICKER} (Nifty 50) latest daily close on {b_bar.date} is {b_bar.close:.2f} (unadjusted index level).",
                publisher=f"NSE / {hist_src}",
                tier="tier1_official",
                source_type="market_data",
                url=hist_url,
                retrieved_at=snap.fetched_at,
                as_of=b_bar.date,
            ),
        )

    # 3. Verified feed claims -> ONLY reference their cited EvidenceStore passage verbatim
    if verifications:
        for v in verifications:
            if v.verdict != ClaimVerdict.verified:
                continue
            for cit in v.evidence:
                if ":" not in cit.citation:
                    continue
                doc_id, pid = cit.citation.split(":", 1)
                found = store.get_passage(doc_id, pid)
                if found is None:
                    continue
                doc, passage = found
                _add_fact(
                    facts,
                    seen_ids,
                    Fact(
                        fact_id=cit.citation,
                        text=passage.text,
                        publisher=doc.publisher,
                        tier=doc.tier,
                        source_type=doc.source_type,
                        url=doc.url,
                        retrieved_at=doc.retrieved_at,
                        as_of=doc.published_at,
                    ),
                )

    # 4. Company tier1 facts (corporate actions + top results passages)
    bundles = store.list_bundles()
    company_ca_facts: list[Fact] = []
    company_results_doc_ids: set[str] = set()
    vendor_facts: list[Fact] = []

    for bundle in bundles:
        doc = bundle.doc
        if doc.ticker != canonical_ticker:
            continue
        if doc.tier == "tier1_official" and doc.source_type == "exchange_corporate_action":
            for p in bundle.passages:
                company_ca_facts.append(
                    Fact(
                        fact_id=f"{doc.doc_id}:{p.passage_id}",
                        text=p.text,
                        publisher=doc.publisher,
                        tier=doc.tier,
                        source_type=doc.source_type,
                        url=doc.url,
                        retrieved_at=doc.retrieved_at,
                        as_of=doc.published_at,
                    )
                )
        elif doc.tier == "tier1_official" and doc.source_type in ("company_results_excerpt", "official_document_excerpt"):
            company_results_doc_ids.add(doc.doc_id)
        elif doc.tier == "tier3_vendor" or doc.source_type == "vendor_fundamental_data":
            for p in bundle.passages:
                vendor_facts.append(
                    Fact(
                        fact_id=f"{doc.doc_id}:{p.passage_id}",
                        text=p.text,
                        publisher=f"{doc.publisher} (unofficial vendor data)",
                        tier="tier3_vendor",
                        source_type=doc.source_type,
                        url=doc.url,
                        retrieved_at=doc.retrieved_at,
                        as_of=doc.published_at,
                    )
                )

    for cf in company_ca_facts[:4]:
        _add_fact(facts, seen_ids, cf)

    # Rank company results passages via BM25 for highest information density
    if company_results_doc_ids:
        hits = store.search(
            f"{canonical_ticker} revenue profit EBITDA margin growth guidance outlook risks",
            top_k=30,
        )
        added_res = 0
        for hit in hits:
            if hit.doc_id not in company_results_doc_ids:
                continue
            found = store.get_passage(hit.doc_id, hit.passage_id)
            if found is None:
                continue
            doc, passage = found
            _add_fact(
                facts,
                seen_ids,
                Fact(
                    fact_id=hit.citation,
                    text=passage.text,
                    publisher=doc.publisher,
                    tier=doc.tier,
                    source_type=doc.source_type,
                    url=doc.url,
                    retrieved_at=doc.retrieved_at,
                    as_of=doc.published_at,
                ),
            )
            added_res += 1
            if added_res >= 10:
                break

    # 5. Macro RBI passages (tier1_official)
    macro_hits = store.search(
        "RBI policy repo rate SDF MSF inflation CPI GDP growth liquidity banking",
        top_k=12,
    )
    added_macro = 0
    for hit in macro_hits:
        if hit.tier != "tier1_official" or not hit.doc_id.startswith("rbi_"):
            continue
        found = store.get_passage(hit.doc_id, hit.passage_id)
        if found is None:
            continue
        doc, passage = found
        _add_fact(
            facts,
            seen_ids,
            Fact(
                fact_id=hit.citation,
                text=passage.text,
                publisher=doc.publisher,
                tier=doc.tier,
                source_type=doc.source_type,
                url=doc.url,
                retrieved_at=doc.retrieved_at,
                as_of=doc.published_at,
            ),
        )
        added_macro += 1
        if added_macro >= 6:
            break

    # 6. Vendor fundamentals (tier3_vendor, labeled unofficial vendor data)
    for vf in vendor_facts:
        if len(facts) >= max_facts:
            break
        _add_fact(facts, seen_ids, vf)

    facts = facts[:max_facts]

    # 7. Evidence gaps & coverage summary
    coverage_by_type: dict[str, int] = {}
    for f in facts:
        coverage_by_type[f.source_type] = coverage_by_type.get(f.source_type, 0) + 1

    has_tier1_results = bool(company_results_doc_ids)
    has_vendor = len(vendor_facts) > 0
    evidence_gaps: list[str] = []
    if not has_tier1_results:
        evidence_gaps.append(
            f"No tier1_official company quarterly results excerpt in evidence store for {canonical_ticker}."
        )
    if has_vendor and not has_tier1_results:
        evidence_gaps.append(
            "Company fundamental metrics rely on unofficial vendor data (tier3_vendor) only."
        )
    elif has_vendor:
        evidence_gaps.append(
            "Vendor valuation/ratio metrics (tier3_vendor) are unofficial and require tier1 corroboration."
        )
    if snap.is_stale:
        evidence_gaps.append(f"Market data served from local cache (stale): {snap.freshness_note}")
    if any("unadjusted" in n.lower() for n in snap.data_quality_notes) or "unadjusted" in snap.freshness_note.lower():
        evidence_gaps.append("Market prices are unadjusted (dividends/splits not adjusted in price series).")
    evidence_gaps.append("No intraday tick data; analysis uses daily bars and delayed/cached snapshot only.")

    hash_payload = {
        "ticker": canonical_ticker,
        "facts": [(f.fact_id, f.text) for f in facts],
        "gaps": evidence_gaps,
    }
    sheet_hash = hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]

    return FactSheet(
        ticker=canonical_ticker,
        benchmark=BENCHMARK_TICKER,
        sector=sector,
        facts=facts,
        evidence_gaps=evidence_gaps,
        coverage_summary={
            "total_facts": len(facts),
            "by_source_type": coverage_by_type,
            "has_tier1_company_results": has_tier1_results,
            "has_vendor_only_fundamentals": has_vendor and not has_tier1_results,
        },
        data_freshness={
            "market_source": snap.source.value,
            "history_source": hist_src,
            "fetched_at": snap.fetched_at,
            "latest_bar_date": latest_date,
            "is_stale": snap.is_stale,
            "freshness_note": snap.freshness_note,
        },
        sheet_hash=sheet_hash,
    )
