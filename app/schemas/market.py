"""Pydantic schemas for normalized market data and deterministic features."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DataSource(str, Enum):
    """Honest origin label for a market snapshot, history, or quote."""

    nse_mcp = "nse_mcp"
    yfinance = "yfinance"
    cache = "cache"


class PriceBar(BaseModel):
    """Single daily OHLCV price bar."""

    date: str
    open: float
    high: float
    low: float
    close: float
    volume: int


class Quote(BaseModel):
    """Latest available quote for a ticker."""

    ticker: str
    price: float
    as_of: str
    source: DataSource
    is_delayed: bool


class MarketSnapshot(BaseModel):
    """Normalized market data bundle for one stock and its benchmark."""

    ticker: str
    name: str
    sector: str
    benchmark: str
    bars: list[PriceBar]
    benchmark_bars: list[PriceBar]
    quote: Quote | None = None
    source: DataSource
    history_source: DataSource
    quote_source: DataSource | None = None
    fetched_at: str
    is_stale: bool
    freshness_note: str
    data_quality_notes: list[str] = Field(default_factory=list)
    fundamentals: dict[str, Any] | None = None


class FeatureSet(BaseModel):
    """Deterministic quantitative features computed from price bars."""

    ticker: str
    benchmark: str
    bar_count: int
    aligned_bar_count: int = 0
    return_1w_pct: float | None = None
    return_4w_pct: float | None = None
    return_12w_pct: float | None = None
    annualized_volatility_pct: float | None = None
    max_drawdown_pct: float | None = None
    relative_strength_4w_pct: float | None = None
    relative_strength_12w_pct: float | None = None
    beta: float | None = None
    ma_50: float | None = None
    ma_200: float | None = None
    ma_trend: str | None = None
    reasons: dict[str, str] = Field(default_factory=dict)


class MarketDataResponse(BaseModel):
    """Combined API response for GET /api/market/{ticker}."""

    snapshot: MarketSnapshot
    features: FeatureSet
