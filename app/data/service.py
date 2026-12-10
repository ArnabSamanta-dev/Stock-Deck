"""Market data orchestration with fallback, retries, rate limiting, and quality checks."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TypeVar

from app.data.features import compute_features
from app.data.providers.base import MarketDataProvider, ProviderUnavailable
from app.data.providers.cache_provider import CacheProvider
from app.data.providers.nse_mcp import NseMcpProvider
from app.data.providers.yfinance_provider import YFinanceProvider
from app.data.universe import (
    BENCHMARK_NAME,
    BENCHMARK_TICKER,
    get_universe_stock,
)
from app.schemas.market import (
    DataSource,
    MarketDataResponse,
    MarketSnapshot,
    PriceBar,
    Quote,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

MIN_BARS = 200
_CORP_ACTION_JUMP_THRESHOLD = 0.20
_IST = timezone(timedelta(hours=5, minutes=30))


def _most_recent_weekday_ist() -> str:
    """Return the most recent Mon-Fri calendar date in IST (yyyy-MM-dd)."""
    d = datetime.now(_IST).date()
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d.isoformat()


def _adjustment_note(history_source: DataSource) -> str:
    if history_source == DataSource.nse_mcp:
        return "Prices are UNADJUSTED raw NSE bhavcopy data (no split/bonus adjustments)."
    if history_source == DataSource.yfinance:
        return "Prices are corporate-action ADJUSTED (splits/dividends) by Yahoo Finance."
    return "Price adjustment status reflects the original cached history source."


def build_data_quality_notes(
    ticker: str,
    bars: list[PriceBar],
    benchmark_bars: list[PriceBar],
    history_source: DataSource,
) -> list[str]:
    """Run deterministic data quality checks, log warnings, and return notes."""
    notes: list[str] = []

    if bars:
        latest_date = bars[-1].date
        ref_date = (
            benchmark_bars[-1].date
            if benchmark_bars and ticker != BENCHMARK_TICKER
            else _most_recent_weekday_ist()
        )
        if latest_date >= ref_date:
            notes.append(
                f"Latest bar date: {latest_date} (matches most recent trading day {ref_date})."
            )
        else:
            msg = (
                f"Latest bar date: {latest_date} "
                f"(lags most recent trading day {ref_date})."
            )
            logger.warning("%s: %s", ticker, msg)
            notes.append(msg)

        for idx in range(1, len(bars)):
            prev_c = bars[idx - 1].close
            curr_c = bars[idx].close
            if prev_c <= 0:
                continue
            pct_move = (curr_c / prev_c) - 1.0
            if abs(pct_move) > _CORP_ACTION_JUMP_THRESHOLD:
                msg = (
                    f"Possible corporate action (split/bonus) or data anomaly on "
                    f"{bars[idx].date}: close-to-close move {pct_move * 100:+.2f}% "
                    f"({prev_c:.2f} -> {curr_c:.2f})."
                )
                logger.warning("%s: %s", ticker, msg)
                notes.append(msg)
    else:
        notes.append("No price bars available.")

    notes.append(_adjustment_note(history_source))
    return notes


class SimpleRateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(self, min_interval_seconds: float = 0.15) -> None:
        self._min_interval = max(0.0, min_interval_seconds)
        self._lock = threading.Lock()
        self._last_call = 0.0

    def wait(self) -> None:
        if self._min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call
            if elapsed < self._min_interval:
                time.sleep(self._min_interval - elapsed)
            self._last_call = time.monotonic()


class MarketDataService:
    """Fetches normalized market snapshots with NSE MCP -> yfinance -> cache fallback."""

    def __init__(
        self,
        *,
        live_providers: list[MarketDataProvider] | None = None,
        cache_provider: CacheProvider | None = None,
        min_bars: int = MIN_BARS,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        min_interval_seconds: float = 0.15,
    ) -> None:
        self._live_providers: list[MarketDataProvider] = (
            live_providers
            if live_providers is not None
            else [NseMcpProvider(), YFinanceProvider()]
        )
        self._cache = cache_provider or CacheProvider()
        self._min_bars = max(1, min_bars)
        self._max_attempts = max(1, max_attempts)
        self._backoff_base = max(0.0, backoff_base_seconds)
        self._rate_limiter = SimpleRateLimiter(min_interval_seconds=min_interval_seconds)

    def _call_with_retry(self, label: str, fn: Callable[[], T]) -> T:
        """Execute a provider call with rate limiting and exponential backoff."""
        last_exc: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            self._rate_limiter.wait()
            try:
                return fn()
            except ProviderUnavailable as exc:
                last_exc = exc
                logger.warning(
                    "%s failed (attempt %d/%d): %s",
                    label,
                    attempt,
                    self._max_attempts,
                    exc,
                )
            except Exception as exc:
                last_exc = ProviderUnavailable(f"{type(exc).__name__}: {exc}")
                logger.warning(
                    "%s unexpected error (attempt %d/%d): %s",
                    label,
                    attempt,
                    self._max_attempts,
                    type(exc).__name__,
                )
            if attempt < self._max_attempts and self._backoff_base > 0:
                time.sleep(self._backoff_base * (2 ** (attempt - 1)))

        assert last_exc is not None
        raise last_exc

    def _best_effort_fundamentals(self, ticker: str) -> dict | None:
        if ticker == BENCHMARK_TICKER:
            return None
        for provider in self._live_providers:
            fetch_fn = getattr(provider, "fetch_fundamentals", None)
            if callable(fetch_fn):
                try:
                    return fetch_fn(ticker)
                except Exception:
                    return None
        return None

    def _fetch_history_with_min_bars(
        self,
        ticker: str,
        days: int,
    ) -> tuple[list[PriceBar], DataSource]:
        """Try live providers in order; fall back for history if fewer than MIN_BARS."""
        best_bars: list[PriceBar] | None = None
        best_source: DataSource | None = None

        for provider in self._live_providers:
            try:
                bars = self._call_with_retry(
                    f"{provider.source.value}.fetch_history({ticker})",
                    lambda p=provider: p.fetch_history(ticker, days=days),
                )
            except ProviderUnavailable as exc:
                logger.info(
                    "History provider %s unavailable for %s (%s); trying next.",
                    provider.source.value,
                    ticker,
                    exc,
                )
                continue

            if len(bars) >= self._min_bars:
                return bars, provider.source

            logger.warning(
                "History provider %s returned %d bars (< MIN_BARS=%d) for %s; "
                "trying fallback for history.",
                provider.source.value,
                len(bars),
                self._min_bars,
                ticker,
            )
            if best_bars is None or len(bars) > len(best_bars):
                best_bars = bars
                best_source = provider.source

        if best_bars is not None and best_source is not None:
            return best_bars, best_source

        raise ProviderUnavailable(f"All live history providers failed for {ticker}")

    def _fetch_quote_best_effort(self, ticker: str) -> tuple[Quote | None, DataSource | None]:
        for provider in self._live_providers:
            try:
                quote = self._call_with_retry(
                    f"{provider.source.value}.fetch_quote({ticker})",
                    lambda p=provider: p.fetch_quote(ticker),
                )
                if quote is not None:
                    return quote, provider.source
            except ProviderUnavailable:
                continue
        return None, None

    def get_snapshot(self, ticker: str, days: int = 365) -> MarketSnapshot:
        """Fetch a MarketSnapshot for a universe ticker or benchmark using fallback."""
        normalized = ticker.upper()
        if normalized == BENCHMARK_TICKER:
            name = BENCHMARK_NAME
            sector = "Index"
        else:
            stock = get_universe_stock(normalized)
            if stock is None:
                raise KeyError(f"Unsupported ticker: {ticker}")
            name = stock.name
            sector = stock.sector

        try:
            bars, history_source = self._fetch_history_with_min_bars(normalized, days)
            if normalized == BENCHMARK_TICKER:
                benchmark_bars = bars
            else:
                benchmark_bars, _ = self._fetch_history_with_min_bars(
                    BENCHMARK_TICKER, days
                )

            quote, quote_source = self._fetch_quote_best_effort(normalized)
            fetched_at = datetime.now(timezone.utc).isoformat()

            note_parts = [f"Live history from {history_source.value} fetched at {fetched_at}"]
            if history_source == DataSource.nse_mcp:
                note_parts.append("NSE bhavcopy prices are unadjusted")
            if quote is not None and quote.is_delayed:
                if quote_source == DataSource.nse_mcp:
                    note_parts.append("NSE cm market-data quote is delayed ~1-3 minutes")
                else:
                    note_parts.append(f"Quote from {quote_source.value} is delayed")

            quality_notes = build_data_quality_notes(
                normalized, bars, benchmark_bars, history_source
            )

            snapshot = MarketSnapshot(
                ticker=normalized,
                name=name,
                sector=sector,
                benchmark=BENCHMARK_TICKER,
                bars=bars,
                benchmark_bars=benchmark_bars,
                quote=quote,
                source=history_source,
                history_source=history_source,
                quote_source=quote_source,
                fetched_at=fetched_at,
                is_stale=False,
                freshness_note="; ".join(note_parts) + ".",
                data_quality_notes=quality_notes,
                fundamentals=self._best_effort_fundamentals(normalized),
            )
            self._cache.write_snapshot(snapshot)
            return snapshot
        except ProviderUnavailable:
            pass

        cached = self._cache.read_snapshot(normalized)
        if cached is not None:
            cached_quote = (
                cached.quote.model_copy(update={"source": DataSource.cache})
                if cached.quote is not None
                else None
            )
            return cached.model_copy(
                update={
                    "source": DataSource.cache,
                    "quote": cached_quote,
                    "is_stale": True,
                    "freshness_note": (
                        f"Served from cache fetched at {cached.fetched_at} "
                        f"(original history_source={cached.history_source.value})."
                    ),
                }
            )

        raise ProviderUnavailable(
            f"All live providers failed for {normalized} and no cached snapshot exists."
        )

    def get_market_data(self, ticker: str, days: int = 365) -> MarketDataResponse:
        """Return MarketSnapshot plus deterministic FeatureSet for a universe ticker."""
        snapshot = self.get_snapshot(ticker, days=days)
        features = compute_features(
            snapshot.bars,
            snapshot.benchmark_bars,
            ticker=snapshot.ticker,
            benchmark=snapshot.benchmark,
        )
        return MarketDataResponse(snapshot=snapshot, features=features)
