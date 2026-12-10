"""Disk cache provider reading/writing MarketSnapshot JSON files."""

from __future__ import annotations

import json
from pathlib import Path

from app.data.providers.base import ProviderUnavailable
from app.schemas.market import DataSource, MarketSnapshot, PriceBar, Quote

DEFAULT_CACHE_DIR = Path("data/cache")


def _safe_filename(ticker: str) -> str:
    """Convert ticker (including ^NSEI) to a Windows/POSIX-safe filename."""
    return ticker.upper().replace("^", "_") + ".json"


class CacheProvider:
    """Reads and writes MarketSnapshot JSON files on disk."""

    source = DataSource.cache

    def __init__(self, cache_dir: Path | str = DEFAULT_CACHE_DIR) -> None:
        self._cache_dir = Path(cache_dir)

    def _path_for(self, ticker: str) -> Path:
        return self._cache_dir / _safe_filename(ticker)

    def write_snapshot(self, snapshot: MarketSnapshot) -> Path:
        """Persist a MarketSnapshot to disk."""
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path_for(snapshot.ticker)
        path.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
        return path

    def read_snapshot(self, ticker: str) -> MarketSnapshot | None:
        """Load a cached MarketSnapshot from disk, or return None if missing/corrupt."""
        path = self._path_for(ticker)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return MarketSnapshot.model_validate(raw)
        except Exception:
            return None

    def fetch_history(self, ticker: str, days: int = 365) -> list[PriceBar]:
        """Return cached bars for ticker, or raise ProviderUnavailable."""
        snap = self.read_snapshot(ticker)
        if snap is None or not snap.bars:
            raise ProviderUnavailable(f"No cached history for {ticker}")
        return snap.bars[-days:] if days > 0 else snap.bars

    def fetch_quote(self, ticker: str) -> Quote | None:
        """Return cached quote if present, labeled with cache source."""
        snap = self.read_snapshot(ticker)
        if snap is None or snap.quote is None:
            return None
        return snap.quote.model_copy(update={"source": DataSource.cache})
