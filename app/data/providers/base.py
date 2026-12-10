"""Market data provider interfaces and exceptions."""

from __future__ import annotations

from typing import Protocol

from app.schemas.market import DataSource, PriceBar, Quote


class ProviderUnavailable(Exception):
    """Raised when a market data provider cannot fulfill a request."""


class MarketDataProvider(Protocol):
    """Common interface implemented by all market data providers."""

    source: DataSource

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        """Fetch daily OHLCV bars sorted ascending by date."""
        ...

    def fetch_quote(self, ticker: str) -> Quote | None:
        """Fetch latest quote, or None if unavailable."""
        ...
