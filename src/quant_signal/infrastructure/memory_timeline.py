"""In-memory twin of ``db/timeline_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from quant_signal.domain.models import MarketEvent, MarketStockDay
from quant_signal.infrastructure.db.timeline_repository import MARKET_MEAN_MAX_MOVE


class MemoryTimelineMixin:
    # ``_market_rows`` comes from ``MemoryQuantRepository``.
    _market_rows: Callable[[str | None, date | None], list[MarketStockDay]]

    def _tl_rows(self, start: date | None, as_of: date) -> list[MarketStockDay]:
        """One row per (symbol, trading_date): the newest ``available_at``, then source name
        (the same choice as the Postgres query)."""
        best: dict[tuple[str, date], MarketStockDay] = {}
        for row in self._market_rows(None, as_of):
            if start is not None and row.trading_date < start:
                continue
            key = (row.symbol, row.trading_date)
            known = best.get(key)
            if known is None or (row.available_at, row.source) > (known.available_at, known.source):
                best[key] = row
        return sorted(best.values(), key=lambda r: (r.symbol, r.trading_date))

    async def timeline_stock_prices(
        self, symbols: list[str], start: date, as_of: date
    ) -> dict[str, list[tuple[date, float, float]]]:
        wanted = {s.upper() for s in symbols}
        out: dict[str, list[tuple[date, float, float]]] = {}
        for row in self._tl_rows(start, as_of):
            if row.symbol in wanted:
                out.setdefault(row.symbol, []).append((row.trading_date, row.close, row.change))
        return out

    async def timeline_market_mean(self, start: date, as_of: date) -> dict[date, float]:
        sums: dict[date, list[float]] = {}
        for row in self._tl_rows(start, as_of):
            previous = row.close - row.change
            if previous > 0 and abs(row.change) <= MARKET_MEAN_MAX_MOVE * previous:
                sums.setdefault(row.trading_date, []).append(row.change / previous)
        return {day: sum(v) / len(v) for day, v in sorted(sums.items())}

    async def timeline_events(
        self,
        symbols: list[str] | None,
        since: datetime,
        as_of: datetime,
        *,
        material_only: bool = False,
    ) -> list[MarketEvent]:
        events = await self.list_market_events(symbols, since, as_of)  # type: ignore[attr-defined]
        return [e for e in events if e.kind == "material"] if material_only else events

    async def timeline_names(self, symbols: list[str], as_of: date) -> dict[str, str]:
        wanted = {s.upper() for s in symbols}
        newest: dict[str, MarketStockDay] = {}
        for row in self._market_rows(None, as_of):
            if row.symbol in wanted and (
                row.symbol not in newest or row.trading_date > newest[row.symbol].trading_date
            ):
                newest[row.symbol] = row
        return {symbol: row.name for symbol, row in newest.items()}
