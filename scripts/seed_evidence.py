"""Seed data/evidence/ with real verbatim official excerpts and market-data facts."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup

from app.data.features import compute_features
from app.data.providers.cache_provider import CacheProvider
from app.data.providers.nse_mcp import BHAVCOPY_MCP_URL, _MCP_HEADERS
from app.data.universe import BENCHMARK_TICKER, get_universe
from app.evidence.store import EvidenceDoc, EvidencePassage, EvidenceStore

RBI_DEC_2026_URL = "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116"
RBI_OCT_2026_URL = "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=63742"
RBI_MPR_OCT_2026_URL = "https://www.rbi.org.in/Scripts/PublicationsView.aspx?id=23426"


def _fetch_rbi_passages(
    *,
    doc_id: str,
    title: str,
    url: str,
    published_at: str,
    retrieved_at: str,
    keywords: tuple[str, ...],
    max_passages: int = 8,
) -> tuple[EvidenceDoc, list[EvidencePassage]] | None:
    try:
        resp = httpx.get(
            url,
            timeout=20.0,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception:
        return None

    passages: list[EvidencePassage] = []
    cursor = 0
    seen: set[str] = set()

    for tag in soup.find_all(["p", "li"]):
        text = " ".join(tag.get_text(" ", strip=True).split())
        if len(text) < 60 or len(text) > 1200:
            continue
        lower = text.lower()
        if not any(k in lower for k in keywords):
            continue
        if text in seen:
            continue
        seen.add(text)
        pid = f"p{len(passages) + 1}"
        passages.append(
            EvidencePassage(
                doc_id=doc_id,
                passage_id=pid,
                text=text,
                char_span=(cursor, cursor + len(text)),
            )
        )
        cursor += len(text) + 1
        if len(passages) >= max_passages:
            break

    if not passages:
        return None

    doc = EvidenceDoc(
        doc_id=doc_id,
        title=title,
        url=url,
        publisher="Reserve Bank of India (rbi.org.in)",
        tier="tier1_official",
        retrieved_at=retrieved_at,
        published_at=published_at,
        source_type="official_document_excerpt",
    )
    return doc, passages


def _fetch_nse_corporate_actions(
    *,
    symbol: str,
    ticker: str,
    retrieved_at: str,
) -> tuple[EvidenceDoc, list[EvidencePassage]] | None:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "get_corporate_actions",
            "arguments": {"symbol": symbol, "fromDate": "2026-01-01", "toDate": "2026-12-10"},
        },
    }
    try:
        resp = httpx.post(BHAVCOPY_MCP_URL, json=payload, headers=_MCP_HEADERS, timeout=15.0)
        if resp.status_code != 200:
            return None
        rpc = resp.json()
        raw_text = rpc["result"]["content"][0]["text"]
        data = json.loads(raw_text)
        actions = data.get("actions") or []
    except Exception:
        return None

    if not actions:
        return None

    doc_id = f"nse_ca_{symbol.lower()}_2026"
    passages: list[EvidencePassage] = []
    cursor = 0
    for idx, act in enumerate(actions[:5], start=1):
        ex_date = act.get("exDate", "unknown")
        act_type = act.get("actionType", "ACTION")
        purpose = act.get("purpose", "")
        adj = act.get("adjustmentFactor", "")
        text = (
            f"NSE Corporate Action for {symbol} ({ticker}): {act_type} on ex-date {ex_date}, "
            f"purpose: {purpose} (adjustmentFactor={adj})."
        )
        passages.append(
            EvidencePassage(
                doc_id=doc_id,
                passage_id=f"p{idx}",
                text=text,
                char_span=(cursor, cursor + len(text)),
            )
        )
        cursor += len(text) + 1

    latest_date = str(actions[-1].get("exDate") or "2026-01-01")
    doc = EvidenceDoc(
        doc_id=doc_id,
        title=f"NSE Corporate Actions 2026 — {symbol} (get_corporate_actions)",
        url=BHAVCOPY_MCP_URL,
        publisher="NSE",
        tier="tier1_official",
        retrieved_at=retrieved_at,
        published_at=latest_date,
        source_type="exchange_corporate_action",
    )
    return doc, passages


def _build_market_data_evidence(
    *,
    ticker: str,
    cache: CacheProvider,
    retrieved_at: str,
) -> tuple[EvidenceDoc, list[EvidencePassage]] | None:
    snap = cache.read_snapshot(ticker)
    if snap is None or not snap.bars:
        return None
    feats = compute_features(
        snap.bars,
        snap.benchmark_bars,
        ticker=snap.ticker,
        benchmark=snap.benchmark,
    )
    latest = snap.bars[-1]
    doc_id = f"market:{snap.ticker}:{latest.date}"
    text = (
        f"NSE market data for {snap.ticker} as of {latest.date}: "
        f"close={latest.close:.2f}, 1w_return={feats.return_1w_pct}%, "
        f"4w_return={feats.return_4w_pct}%, 12w_return={feats.return_12w_pct}%, "
        f"rel_strength_4w={feats.relative_strength_4w_pct}%, "
        f"annualized_vol={feats.annualized_volatility_pct}%, beta={feats.beta}."
    )
    doc = EvidenceDoc(
        doc_id=doc_id,
        title=f"NSE Market Summary — {snap.ticker} ({latest.date})",
        url=BHAVCOPY_MCP_URL,
        publisher="NSE",
        tier="tier1_official",
        retrieved_at=retrieved_at,
        published_at=latest.date,
        source_type="market_data",
    )
    passage = EvidencePassage(
        doc_id=doc_id,
        passage_id="summary",
        text=text,
        char_span=(0, len(text)),
    )
    return doc, [passage]


def main() -> int:
    store = EvidenceStore()
    cache = CacheProvider()
    now = datetime.now(timezone.utc).isoformat()
    stored: list[tuple[str, str, int, str]] = []
    missing: list[str] = []

    rbi_specs = [
        (
            "rbi_mpc_2026_12_04",
            "RBI Monetary Policy Statement, December 2-4, 2026",
            RBI_DEC_2026_URL,
            "2026-12-04",
            ("repo rate", "standing deposit facility", "marginal standing facility", "calibrated tightening", "real gdp growth", "cpi inflation", "liquidity", "banking"),
            8,
        ),
        (
            "rbi_mpc_2026_10_07",
            "RBI Monetary Policy Statement, October 5-7, 2026",
            RBI_OCT_2026_URL,
            "2026-10-07",
            ("repo rate", "standing deposit facility", "marginal standing facility", "calibrated tightening", "real gdp growth", "cpi inflation"),
            6,
        ),
        (
            "rbi_mpr_2026_10",
            "RBI Monetary Policy Report — October 2026",
            RBI_MPR_OCT_2026_URL,
            "2026-10-07",
            ("growth", "inflation", "gdp", "cpi", "crude", "monsoon", "demand", "supply"),
            6,
        ),
    ]
    for doc_id, title, url, pub, kws, limit in rbi_specs:
        res = _fetch_rbi_passages(
            doc_id=doc_id,
            title=title,
            url=url,
            published_at=pub,
            retrieved_at=now,
            keywords=kws,
            max_passages=limit,
        )
        if res is None:
            missing.append(f"{doc_id} ({url})")
        else:
            doc, passages = res
            store.save_bundle(doc, passages)
            stored.append((doc.doc_id, doc.source_type, len(passages), doc.url))

    for stock in get_universe():
        res = _fetch_nse_corporate_actions(
            symbol=stock.nse_symbol,
            ticker=stock.ticker,
            retrieved_at=now,
        )
        if res is None:
            missing.append(f"nse_ca_{stock.nse_symbol.lower()}_2026")
        else:
            doc, passages = res
            store.save_bundle(doc, passages)
            stored.append((doc.doc_id, doc.source_type, len(passages), doc.url))

        mkt_res = _build_market_data_evidence(ticker=stock.ticker, cache=cache, retrieved_at=now)
        if mkt_res is None:
            missing.append(f"market:{stock.ticker} (run seed_cache first)")
        else:
            doc, passages = mkt_res
            store.save_bundle(doc, passages)
            stored.append((doc.doc_id, doc.source_type, len(passages), doc.url))

    # Also add benchmark market_data evidence
    bench_res = _build_market_data_evidence(ticker=BENCHMARK_TICKER, cache=cache, retrieved_at=now)
    if bench_res is not None:
        doc, passages = bench_res
        store.save_bundle(doc, passages)
        stored.append((doc.doc_id, doc.source_type, len(passages), doc.url))

    # Company quarterly results press releases: NSE MCP has no results/filing tool beyond get_corporate_actions,
    # and corporate IR press releases are binary PDFs or 403-protected. Record honestly as MISSING.
    for stock in get_universe():
        missing.append(
            f"company_results_{stock.nse_symbol.lower()} (no HTML/MCP quarterly results endpoint; PDF/403 skipped)"
        )

    print("=== Evidence Store Seed Summary ===")
    print(f"Stored documents: {len(stored)}")
    for doc_id, stype, count, url in stored:
        print(f"  - {doc_id} [{stype}]: {count} passages ({url})")
    print(f"MISSING items ({len(missing)}):")
    for m in missing:
        print(f"  - {m}")

    return 0 if stored else 1


if __name__ == "__main__":
    sys.exit(main())
