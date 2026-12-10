"""NSE MCP provider using verified Streamable HTTP JSON-RPC tools."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any

import httpx

from app.data.providers.base import ProviderUnavailable
from app.data.universe import BENCHMARK_TICKER
from app.schemas.market import DataSource, PriceBar, Quote

BHAVCOPY_MCP_URL = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
CMMKT_MCP_URL = "https://mcp.nseindia.in/cmmkt/mcp"

_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}

# Documented get_stock_history cap: max 3 months per call, paginated via next_end_date.
_STOCK_CHUNK_MONTHS = 3
_INDEX_MAX_MONTHS = 12


class NseMcpProvider:
    """Market data provider backed by NSE's unauthenticated Streamable HTTP MCP servers."""

    source = DataSource.nse_mcp

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self._timeout = timeout_seconds

    def _call_tool(self, url: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a JSON-RPC tools/call on an NSE MCP server and parse its JSON text."""
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, json=payload, headers=_MCP_HEADERS)
            if resp.status_code != 200:
                raise ProviderUnavailable(f"NSE MCP HTTP {resp.status_code} for {name}")
            rpc = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"NSE MCP network error: {type(exc).__name__}") from exc
        except ValueError as exc:
            raise ProviderUnavailable("NSE MCP returned invalid JSON") from exc

        if "error" in rpc:
            raise ProviderUnavailable(f"NSE MCP RPC error: {rpc['error']}")

        result = rpc.get("result") or {}
        if result.get("isError"):
            raise ProviderUnavailable(f"NSE MCP tool {name} returned isError=true")

        content = result.get("content") or []
        if not content or not isinstance(content[0], dict) or "text" not in content[0]:
            raise ProviderUnavailable(f"NSE MCP tool {name} returned empty content")

        try:
            return json.loads(content[0]["text"])
        except (TypeError, ValueError) as exc:
            raise ProviderUnavailable(f"NSE MCP tool {name} text is not valid JSON") from exc

    @staticmethod
    def _to_nse_symbol(ticker: str) -> str:
        """Convert Yahoo-style .NS ticker to bare NSE equity symbol."""
        return ticker.upper().removesuffix(".NS")

    @staticmethod
    def _parse_rows(rows: list[dict[str, Any]]) -> list[PriceBar]:
        bars: list[PriceBar] = []
        for row in rows:
            date_str = row.get("date")
            if not date_str:
                continue
            try:
                bars.append(
                    PriceBar(
                        date=str(date_str)[:10],
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=int(float(row.get("volume") or 0)),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return bars

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        """Fetch daily OHLCV bars from NSE Bhavcopy MCP, chunking 3-month stock requests."""
        by_date: dict[str, PriceBar] = {}

        if ticker == BENCHMARK_TICKER:
            months = max(1, min(_INDEX_MAX_MONTHS, math.ceil(days / 30)))
            data = self._call_tool(
                BHAVCOPY_MCP_URL,
                "get_index_history",
                {"indexName": "NIFTY 50", "months": months, "endDate": ""},
            )
            for bar in self._parse_rows(data.get("data") or []):
                by_date[bar.date] = bar
        else:
            symbol = self._to_nse_symbol(ticker)
            total_months = max(1, math.ceil(days / 30))
            chunks = max(1, math.ceil(total_months / _STOCK_CHUNK_MONTHS))
            end_date = ""
            seen_end_dates: set[str] = set()

            for _ in range(chunks):
                data = self._call_tool(
                    BHAVCOPY_MCP_URL,
                    "get_stock_history",
                    {
                        "symbol": symbol,
                        "months": _STOCK_CHUNK_MONTHS,
                        "endDate": end_date,
                    },
                )
                for bar in self._parse_rows(data.get("data") or []):
                    by_date.setdefault(bar.date, bar)

                next_end = str(data.get("next_end_date") or "").strip()
                if not next_end or next_end in seen_end_dates:
                    break
                seen_end_dates.add(next_end)
                end_date = next_end

        if not by_date:
            raise ProviderUnavailable(f"NSE MCP returned no valid bars for {ticker}")

        return sorted(by_date.values(), key=lambda b: b.date)

    def fetch_quote(self, ticker: str) -> Quote | None:
        """Fetch live delayed quote (~1-3 min) from NSE Capital Market MCP."""
        if ticker == BENCHMARK_TICKER:
            data = self._call_tool(
                CMMKT_MCP_URL,
                "cm_get_index_quote",
                {"indexName": "NIFTY 50"},
            )
            idx = data.get("index") or {}
            price = idx.get("last")
            as_of = data.get("updatedAt") or datetime.now(timezone.utc).isoformat()
        else:
            data = self._call_tool(
                CMMKT_MCP_URL,
                "cm_get_stock_quote",
                {"symbol": self._to_nse_symbol(ticker)},
            )
            stock = data.get("stock") or {}
            price = stock.get("lastTradedPrice")
            as_of = data.get("updatedAt") or datetime.now(timezone.utc).isoformat()

        if price is None:
            return None

        return Quote(
            ticker=ticker,
            price=float(price),
            as_of=str(as_of),
            source=self.source,
            is_delayed=True,
        )
