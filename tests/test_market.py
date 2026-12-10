"""Unit tests for the Phase 1/1b market data layer (synthetic/mocked, no real network)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.data.features import compute_features
from app.data.providers.base import ProviderUnavailable
from app.data.providers.cache_provider import CacheProvider
from app.data.service import MIN_BARS, MarketDataService
from app.main import app, get_market_service
from app.schemas.market import DataSource, PriceBar, Quote


def _synthetic_bars(
    closes: list[float],
    start: date = date(2026, 1, 1),
    step_days: int = 1,
) -> list[PriceBar]:
    """Build synthetic daily OHLCV bars for deterministic unit tests (NOT real market data)."""
    bars: list[PriceBar] = []
    for i, c in enumerate(closes):
        d = (start + timedelta(days=i * step_days)).isoformat()
        bars.append(
            PriceBar(
                date=d,
                open=c,
                high=c * 1.01,
                low=c * 0.99,
                close=c,
                volume=1000 + i * 10,
            )
        )
    return bars


class _FailingProvider:
    def __init__(self, source: DataSource) -> None:
        self.source = source

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        raise ProviderUnavailable(f"{self.source.value} forced failure")

    def fetch_quote(self, ticker: str) -> Quote | None:
        raise ProviderUnavailable(f"{self.source.value} forced failure")


class _StaticProvider:
    def __init__(self, source: DataSource, bars: list[PriceBar]) -> None:
        self.source = source
        self._bars = bars

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        return self._bars

    def fetch_quote(self, ticker: str) -> Quote | None:
        return Quote(
            ticker=ticker,
            price=self._bars[-1].close,
            as_of="2026-03-01T00:00:00+00:00",
            source=self.source,
            is_delayed=True,
        )


def test_fallback_order_uses_secondary_when_primary_fails_synthetic(tmp_path: Path) -> None:
    """When primary (nse_mcp) fails, service falls back to secondary (yfinance) on synthetic bars."""
    synthetic = _synthetic_bars([100.0 + i for i in range(210)])
    cache = CacheProvider(cache_dir=tmp_path)
    service = MarketDataService(
        live_providers=[
            _FailingProvider(DataSource.nse_mcp),
            _StaticProvider(DataSource.yfinance, synthetic),
        ],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )

    snap = service.get_snapshot("HDFCBANK.NS")
    assert snap.source == DataSource.yfinance
    assert snap.history_source == DataSource.yfinance
    assert snap.quote_source == DataSource.yfinance
    assert snap.is_stale is False
    assert len(snap.bars) == 210
    assert cache.read_snapshot("HDFCBANK.NS") is not None


def test_min_bars_triggers_history_only_fallback_synthetic(tmp_path: Path) -> None:
    """Bars below MIN_BARS on primary trigger history-only fallback while keeping primary quote."""
    short_synthetic = _synthetic_bars([100.0 + i for i in range(60)])
    full_synthetic = _synthetic_bars([100.0 + i for i in range(MIN_BARS + 20)])
    cache = CacheProvider(cache_dir=tmp_path)

    service = MarketDataService(
        live_providers=[
            _StaticProvider(DataSource.nse_mcp, short_synthetic),
            _StaticProvider(DataSource.yfinance, full_synthetic),
        ],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )

    snap = service.get_snapshot("TCS.NS")
    assert snap.history_source == DataSource.yfinance
    assert snap.source == DataSource.yfinance
    assert snap.quote_source == DataSource.nse_mcp
    assert snap.quote is not None and snap.quote.is_delayed is True
    assert len(snap.bars) == MIN_BARS + 20


def test_cache_fallback_sets_is_stale_and_honest_note_synthetic(tmp_path: Path) -> None:
    """When all live providers fail after caching, cache fallback sets is_stale=True."""
    synthetic = _synthetic_bars([200.0 + i for i in range(210)])
    cache = CacheProvider(cache_dir=tmp_path)

    seeding_service = MarketDataService(
        live_providers=[_StaticProvider(DataSource.nse_mcp, synthetic)],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )
    seeded = seeding_service.get_snapshot("TCS.NS")
    assert seeded.source == DataSource.nse_mcp

    failing_service = MarketDataService(
        live_providers=[
            _FailingProvider(DataSource.nse_mcp),
            _FailingProvider(DataSource.yfinance),
        ],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )
    cached_snap = failing_service.get_snapshot("TCS.NS")
    assert cached_snap.source == DataSource.cache
    assert cached_snap.is_stale is True
    assert seeded.fetched_at in cached_snap.freshness_note
    assert cached_snap.quote is not None
    assert cached_snap.quote.source == DataSource.cache


def test_features_on_synthetic_series_and_short_trend_reason() -> None:
    """Verify FeatureSet math on synthetic series and null ma_trend with reason when < 200 bars."""
    stock_closes = [100.0 + 2.0 * i for i in range(21)]  # 100 -> 140 (+40%)
    bench_closes = [100.0 + 1.0 * i for i in range(21)]  # 100 -> 120 (+20%)
    stock_bars = _synthetic_bars(stock_closes)
    bench_bars = _synthetic_bars(bench_closes)

    feats = compute_features(
        stock_bars,
        bench_bars,
        ticker="RELIANCE.NS",
        benchmark="^NSEI",
    )
    assert feats.bar_count == 21
    assert feats.aligned_bar_count == 21
    assert feats.return_4w_pct == 40.0
    assert feats.relative_strength_4w_pct == 20.0
    assert feats.return_12w_pct is None
    assert "return_12w_pct" in feats.reasons
    assert feats.ma_50 is None
    assert feats.ma_200 is None
    assert feats.ma_trend is None
    assert "ma_trend" in feats.reasons and "200" in feats.reasons["ma_trend"]
    assert feats.max_drawdown_pct == 0.0
    assert feats.annualized_volatility_pct is not None and feats.annualized_volatility_pct > 0
    assert feats.beta is not None and feats.beta > 1.0


def test_features_date_alignment_inner_join_synthetic() -> None:
    """Disjoint dates between synthetic stock & benchmark yield null beta/RS with reasons."""
    stock_bars = _synthetic_bars([100.0 + i for i in range(30)], start=date(2026, 1, 1))
    bench_bars = _synthetic_bars([100.0 + i for i in range(30)], start=date(2026, 6, 1))

    feats = compute_features(
        stock_bars,
        bench_bars,
        ticker="SUNPHARMA.NS",
        benchmark="^NSEI",
    )
    assert feats.aligned_bar_count == 0
    assert feats.beta is None
    assert "beta" in feats.reasons
    assert feats.relative_strength_4w_pct is None
    assert "relative_strength_4w_pct" in feats.reasons


def test_synthetic_25_pct_jump_flagged_in_data_quality_notes(tmp_path: Path) -> None:
    """A synthetic >20% single-day jump is flagged in data_quality_notes."""
    closes = [100.0] * 10 + [125.0] + [126.0] * 10  # +25% jump on day 10
    synthetic = _synthetic_bars(closes)
    cache = CacheProvider(cache_dir=tmp_path)

    service = MarketDataService(
        live_providers=[_StaticProvider(DataSource.nse_mcp, synthetic)],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )
    snap = service.get_snapshot("RELIANCE.NS")
    assert any("25.00%" in note and "corporate action" in note.lower() for note in snap.data_quality_notes)
    assert any("UNADJUSTED" in note for note in snap.data_quality_notes)
    assert any("Latest bar date:" in note for note in snap.data_quality_notes)


def test_unknown_ticker_returns_404() -> None:
    """GET /api/market/{ticker} returns 404 for tickers outside the universe."""
    response = TestClient(app).get("/api/market/UNKNOWN.NS")
    assert response.status_code == 404


def test_api_succeeds_from_cache_when_all_live_providers_fail_synthetic(tmp_path: Path) -> None:
    """GET /api/market/HDFCBANK.NS succeeds from cache with is_stale=True when live fails."""
    synthetic = _synthetic_bars([500.0 + i for i in range(30)])
    cache = CacheProvider(cache_dir=tmp_path)

    MarketDataService(
        live_providers=[_StaticProvider(DataSource.nse_mcp, synthetic)],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    ).get_snapshot("HDFCBANK.NS")

    offline_service = MarketDataService(
        live_providers=[
            _FailingProvider(DataSource.nse_mcp),
            _FailingProvider(DataSource.yfinance),
        ],
        cache_provider=cache,
        max_attempts=1,
        backoff_base_seconds=0.0,
        min_interval_seconds=0.0,
    )

    app.dependency_overrides[get_market_service] = lambda: offline_service
    try:
        resp = TestClient(app).get("/api/market/HDFCBANK.NS")
        assert resp.status_code == 200
        body = resp.json()
        assert body["snapshot"]["source"] == "cache"
        assert body["snapshot"]["is_stale"] is True
        assert len(body["snapshot"]["bars"]) == 30
        assert body["features"]["bar_count"] == 30
    finally:
        app.dependency_overrides.clear()
