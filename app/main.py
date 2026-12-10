"""FastAPI entrypoint for promptwaves."""

from datetime import datetime, timezone
from functools import lru_cache
import os
from pathlib import Path
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.analysis.engine import AnalysisEngine
from app.config import get_settings
from app.data.providers.base import ProviderUnavailable
from app.data.service import MarketDataService
from app.data.universe import (
    BENCHMARK_NAME,
    BENCHMARK_TICKER,
    UniverseStock,
    get_universe,
    get_universe_stock,
)
from app.evidence.store import EvidenceSearchHit, get_evidence_store
from app.llm.client import get_llm_client
from app.pipeline.screener import ScreenerService, get_audit_log
from app.risk.service import RiskService
from app.schemas.analysis import AnalysisReport, AnalysisRequest
from app.schemas.feed import AuditLog, FeedItem, FeedScreenRequest, IngestChannel
from app.schemas.market import MarketDataResponse
from app.schemas.risk import (
    CustomStressRequest,
    Order,
    OrderCheck,
    Portfolio,
    RebalanceRequest,
    RiskReport,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
FRONTEND_DIST_DIR = BASE_DIR.parent / "frontend" / "dist"

settings = get_settings()

app = FastAPI(
    title="promptwaves",
    description="Autonomous AI research desk for Indian retail investors (paper trading only).",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:8001",
        "http://127.0.0.1:8001",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
if (FRONTEND_DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST_DIR / "assets"), name="frontend-assets")


@lru_cache
def get_market_service() -> MarketDataService:
    """Return a shared MarketDataService instance."""
    return MarketDataService()


@lru_cache
def get_screener_service() -> ScreenerService:
    """Return a shared ScreenerService instance."""
    return ScreenerService()


@lru_cache
def get_analysis_engine() -> AnalysisEngine:
    """Return a shared AnalysisEngine instance."""
    return AnalysisEngine()


@lru_cache
def get_risk_service() -> RiskService:
    """Return a shared RiskService instance."""
    return RiskService(market_service=get_market_service())


@app.get("/health")
def health() -> dict[str, str | bool]:
    """Liveness check confirming paper-trading-only mode."""
    return {"status": "ok", "paper_trading_only": True}


@app.get("/")
def index() -> FileResponse:
    """Serve the built React UI if present, else the static HTML placeholder."""
    built_index = FRONTEND_DIST_DIR / "index.html"
    if built_index.is_file():
        return FileResponse(built_index)
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/universe")
def list_universe() -> dict[str, object]:
    """Return the static supported stock universe and benchmark metadata."""
    stocks: list[UniverseStock] = get_universe()
    return {
        "benchmark": {"ticker": BENCHMARK_TICKER, "name": BENCHMARK_NAME},
        "stocks": [s.model_dump() for s in stocks],
    }


@app.get("/api/market/{ticker}", response_model=MarketDataResponse)
def get_market_data(
    ticker: str,
    service: MarketDataService = Depends(get_market_service),
) -> MarketDataResponse:
    """Return MarketSnapshot and deterministic FeatureSet for a supported ticker."""
    stock = get_universe_stock(ticker)
    if stock is None:
        raise HTTPException(
            status_code=404,
            detail=f"Ticker '{ticker}' is not in the supported promptwaves universe.",
        )

    try:
        return service.get_market_data(stock.ticker)
    except ProviderUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Market data is temporarily unavailable from all providers and cache.",
        )


@app.post("/api/feed/screen", response_model=AuditLog)
def screen_feed(
    payload: FeedScreenRequest,
    verify: bool = Query(default=True, description="Run evidence verification and disposition."),
    screener: ScreenerService = Depends(get_screener_service),
) -> AuditLog:
    """Screen caller-submitted feed items (channel forced to judge_feed server-side)."""
    now = datetime.now(timezone.utc).isoformat()
    feed_items = [
        FeedItem(
            id=f"judge-{uuid.uuid4().hex[:8]}",
            title=item.title,
            text=item.text,
            source_label=item.source_label,
            ingest_channel=IngestChannel.judge_feed,
            received_at=now,
        )
        for item in payload.items
    ]
    return screener.screen_batch(feed_items, verify=verify)


@app.get("/api/evidence/search", response_model=list[EvidenceSearchHit])
def search_evidence(
    q: str = Query(..., min_length=1, max_length=300),
    top_k: int = Query(default=5, ge=1, le=20),
) -> list[EvidenceSearchHit]:
    """Search stored official evidence passages via BM25."""
    return get_evidence_store().search(q, top_k=top_k)


@app.get("/api/evidence/coverage")
def evidence_coverage() -> dict[str, object]:
    """Return per-ticker passage counts by source_type and flag missing tier1 company evidence."""
    store = get_evidence_store()
    store.reload()
    bundles = store.list_bundles()

    per_ticker: dict[str, dict[str, object]] = {}
    for stock in get_universe():
        counts_by_type: dict[str, int] = {}
        tier1_company_passages = 0
        sym_lower = stock.nse_symbol.lower()

        for b in bundles:
            doc = b.doc
            matches_ticker = (
                doc.ticker == stock.ticker
                or sym_lower in doc.doc_id.lower()
                or stock.ticker in doc.doc_id
            )
            if not matches_ticker:
                continue
            n = len(b.passages)
            counts_by_type[doc.source_type] = counts_by_type.get(doc.source_type, 0) + n
            if doc.tier == "tier1_official" and doc.source_type in (
                "company_results_excerpt",
                "official_document_excerpt",
            ):
                tier1_company_passages += n

        per_ticker[stock.ticker] = {
            "passages_by_source_type": counts_by_type,
            "tier1_company_passages": tier1_company_passages,
            "missing_tier1_company_evidence": tier1_company_passages == 0,
            "limitation_note": (
                "No tier1 company filings/results excerpts ingested yet; only market_data, "
                "corporate actions, and/or tier3_vendor fundamentals are available."
                if tier1_company_passages == 0
                else "Tier1 company evidence available."
            ),
        }

    return {"tickers": per_ticker}


@app.get("/api/feed/audit/{run_id}", response_model=AuditLog)
def read_audit_log(run_id: str) -> AuditLog:
    """Return a stored screening AuditLog by run_id."""
    audit = get_audit_log(run_id)
    if audit is None:
        raise HTTPException(status_code=404, detail=f"Audit run '{run_id}' not found.")
    return audit


@app.get("/api/llm/stats")
def llm_stats() -> dict[str, object]:
    """Return centralized LLM client observability counters (never includes secrets)."""
    return get_llm_client().get_stats()


@app.post("/api/analyze", response_model=AnalysisReport)
def analyze_stock(
    payload: AnalysisRequest,
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> AnalysisReport:
    """Run the full Phase 3 analysis pipeline for a supported universe ticker."""
    if get_universe_stock(payload.ticker) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Ticker '{payload.ticker}' is not in the supported promptwaves universe.",
        )
    try:
        return engine.run_analysis(payload)
    except ProviderUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Market data is temporarily unavailable from all providers and cache.",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _stream_analysis_sse(payload: AnalysisRequest, engine: AnalysisEngine) -> StreamingResponse:
    """Shared SSE generator streaming stage progress events and final AnalysisReport."""
    import json
    import queue
    import threading

    if get_universe_stock(payload.ticker) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Ticker '{payload.ticker}' is not in the supported promptwaves universe.",
        )

    ev_q: queue.Queue[str | None] = queue.Queue()

    def _on_progress(stage: str, status: str, elapsed_ms: float) -> None:
        ev_q.put(
            f"event: progress\ndata: {json.dumps({'stage': stage, 'status': status, 'elapsed_ms': elapsed_ms})}\n\n"
        )

    def _worker() -> None:
        try:
            report = engine.run_analysis(payload, progress_cb=_on_progress)
            ev_q.put(f"event: report\ndata: {report.model_dump_json()}\n\n")
        except Exception:
            ev_q.put(f"event: error\ndata: {json.dumps({'detail': 'Analysis failed.'})}\n\n")
        finally:
            ev_q.put(None)

    threading.Thread(target=_worker, daemon=True).start()

    def _gen():
        while True:
            item = ev_q.get()
            if item is None:
                break
            yield item

    return StreamingResponse(_gen(), media_type="text/event-stream")


@app.get("/api/analyze/stream")
def analyze_stock_stream(
    ticker: str = Query(..., min_length=1),
    horizon_weeks: int = Query(default=4, ge=1, le=12),
    use_cache: bool = Query(default=True),
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> StreamingResponse:
    """Stream stage progress events and final AnalysisReport over Server-Sent Events (GET)."""
    return _stream_analysis_sse(
        AnalysisRequest(ticker=ticker, horizon_weeks=horizon_weeks, use_cache=use_cache),
        engine,
    )


@app.post("/api/analyze/stream")
def analyze_stock_stream_post(
    payload: AnalysisRequest,
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> StreamingResponse:
    """Stream stage progress events and final AnalysisReport over Server-Sent Events (POST, supports injected_items)."""
    return _stream_analysis_sse(payload, engine)


@app.get("/api/report/{run_id}", response_model=AnalysisReport)
def get_analysis_report(
    run_id: str,
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> AnalysisReport:
    """Return a stored AnalysisReport by run_id."""
    report = engine.get_report(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"Report '{run_id}' not found.")
    return report


@app.get("/api/portfolio", response_model=RiskReport)
def get_portfolio_report(
    risk: RiskService = Depends(get_risk_service),
) -> RiskReport:
    """Return current paper portfolio state and full deterministic risk report."""
    return risk.build_risk_report()


@app.post("/api/portfolio/rebalance")
def rebalance_portfolio(
    payload: RebalanceRequest,
    risk: RiskService = Depends(get_risk_service),
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> dict[str, object]:
    """Propose (and optionally apply) a forecast-driven or inverse-vol paper rebalance."""
    forecasts: dict[str, float] = {}
    if payload.use_forecasts:
        for stock in get_universe():
            rep = engine._load_latest(stock.ticker, 4)
            if rep is None:
                try:
                    rep = engine.run_analysis(AnalysisRequest(ticker=stock.ticker, horizon_weeks=4, use_cache=True))
                except Exception:
                    rep = None
            if rep is not None:
                forecasts[stock.ticker] = rep.forecast.final_probability

    proposal, report = risk.rebalance_from_forecasts(
        forecasts,
        use_forecasts=payload.use_forecasts,
        apply=payload.apply,
    )
    return {
        "paper_trading_only": True,
        "proposal": proposal.model_dump(),
        "risk_report": report.model_dump(),
    }


@app.post("/api/portfolio/check-order", response_model=OrderCheck)
def check_paper_order_endpoint(
    payload: Order,
    risk: RiskService = Depends(get_risk_service),
) -> OrderCheck:
    """Check a paper order against position, sector, cash, and shorting limits."""
    if get_universe_stock(payload.ticker) is None:
        raise HTTPException(status_code=404, detail=f"Ticker '{payload.ticker}' not in universe.")
    return risk.check_paper_order(payload)


@app.post("/api/portfolio/order")
def execute_paper_order_endpoint(
    payload: Order,
    risk: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Execute a compliant paper order (or return trimmed/rejected check)."""
    if get_universe_stock(payload.ticker) is None:
        raise HTTPException(status_code=404, detail=f"Ticker '{payload.ticker}' not in universe.")
    chk, portfolio = risk.execute_paper_order(payload)
    return {
        "paper_trading_only": True,
        "check": chk.model_dump(),
        "portfolio": portfolio.model_dump(),
    }


@app.post("/api/portfolio/stress", response_model=RiskReport)
def stress_portfolio_endpoint(
    payload: CustomStressRequest,
    risk: RiskService = Depends(get_risk_service),
) -> RiskReport:
    """Run standard plus custom stress scenarios on the current paper portfolio."""
    return risk.build_risk_report(custom_stress=payload)


@app.post("/api/portfolio/reset", response_model=Portfolio)
def reset_portfolio_endpoint(
    risk: RiskService = Depends(get_risk_service),
) -> Portfolio:
    """Reset the paper portfolio to 100% cash (INR 10,00,000)."""
    return risk.reset()


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)
