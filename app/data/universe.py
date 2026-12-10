"""Static stock universe and benchmark metadata (no market prices)."""

from __future__ import annotations

from pydantic import BaseModel

BENCHMARK_TICKER = "^NSEI"
BENCHMARK_NAME = "Nifty 50"


class UniverseStock(BaseModel):
    """Static metadata for a supported NSE equity."""

    ticker: str
    nse_symbol: str
    name: str
    sector: str


UNIVERSE: tuple[UniverseStock, ...] = (
    UniverseStock(
        ticker="RELIANCE.NS",
        nse_symbol="RELIANCE",
        name="Reliance Industries Ltd.",
        sector="Energy",
    ),
    UniverseStock(
        ticker="HDFCBANK.NS",
        nse_symbol="HDFCBANK",
        name="HDFC Bank Ltd.",
        sector="Banking",
    ),
    UniverseStock(
        ticker="TCS.NS",
        nse_symbol="TCS",
        name="Tata Consultancy Services Ltd.",
        sector="IT",
    ),
    UniverseStock(
        ticker="SUNPHARMA.NS",
        nse_symbol="SUNPHARMA",
        name="Sun Pharmaceutical Industries Ltd.",
        sector="Pharma",
    ),
)

_UNIVERSE_BY_TICKER: dict[str, UniverseStock] = {
    stock.ticker: stock for stock in UNIVERSE
}


def get_universe() -> list[UniverseStock]:
    """Return the ordered list of supported universe stocks."""
    return list(UNIVERSE)


def get_universe_stock(ticker: str) -> UniverseStock | None:
    """Return static metadata for a universe ticker, or None if unsupported."""
    return _UNIVERSE_BY_TICKER.get(ticker.upper())
