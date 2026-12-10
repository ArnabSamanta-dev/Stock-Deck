"""yfinance market data provider (unofficial Yahoo Finance wrapper)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import yfinance as yf

from app.data.providers.base import ProviderUnavailable
from app.schemas.market import DataSource, PriceBar, Quote


class YFinanceProvider:
    """Market data provider backed by yfinance."""

    source = DataSource.yfinance

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self._timeout = timeout_seconds

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        """Fetch daily OHLCV bars from Yahoo Finance."""
        period = "1y" if days <= 365 else "2y"
        try:
            df = yf.Ticker(ticker).history(period=period, interval="1d", timeout=self._timeout)
        except Exception as exc:
            msg = str(exc).lower()
            if "429" in msg or "rate" in msg:
                raise ProviderUnavailable(f"yfinance rate-limited for {ticker}") from exc
            raise ProviderUnavailable(f"yfinance error for {ticker}: {type(exc).__name__}") from exc

        if df is None or df.empty:
            raise ProviderUnavailable(f"yfinance returned empty history for {ticker}")

        required_cols = {"Open", "High", "Low", "Close", "Volume"}
        if not required_cols.issubset(set(df.columns)):
            raise ProviderUnavailable(f"yfinance missing OHLCV columns for {ticker}")

        bars: list[PriceBar] = []
        for idx, row in df.iterrows():
            try:
                close_val = float(row["Close"])
                if close_val != close_val:  # NaN check
                    continue
                date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
                vol_raw = row["Volume"]
                vol = int(vol_raw) if vol_raw == vol_raw else 0
                bars.append(
                    PriceBar(
                        date=date_str,
                        open=round(float(row["Open"]), 4),
                        high=round(float(row["High"]), 4),
                        low=round(float(row["Low"]), 4),
                        close=round(close_val, 4),
                        volume=vol,
                    )
                )
            except (TypeError, ValueError):
                continue

        if not bars:
            raise ProviderUnavailable(f"yfinance produced zero valid bars for {ticker}")

        bars.sort(key=lambda b: b.date)
        return bars

    def fetch_quote(self, ticker: str) -> Quote | None:
        """Fetch latest delayed quote from yfinance fast_info."""
        try:
            info = yf.Ticker(ticker).fast_info
            price = info.get("lastPrice") or info.get("last_price")
            if price is None:
                return None
            return Quote(
                ticker=ticker,
                price=round(float(price), 4),
                as_of=datetime.now(timezone.utc).isoformat(),
                source=self.source,
                is_delayed=True,
            )
        except Exception:
            return None

    def fetch_fundamentals(self, ticker: str) -> dict[str, Any] | None:
        """Best-effort fundamentals from yfinance .info; returns None if unavailable."""
        try:
            info = yf.Ticker(ticker).info
            if not isinstance(info, dict) or not info:
                return None
            fields = {
                "market_cap": info.get("marketCap"),
                "trailing_pe": info.get("trailingPE"),
                "forward_pe": info.get("forwardPE"),
                "price_to_book": info.get("priceToBook"),
                "dividend_yield": info.get("dividendYield"),
                "fifty_two_week_high": info.get("fiftyTwoWeekHigh"),
                "fifty_two_week_low": info.get("fiftyTwoWeekLow"),
                "currency": info.get("currency"),
            }
            cleaned = {k: v for k, v in fields.items() if v is not None}
            return cleaned or None
        except Exception:
            return None
