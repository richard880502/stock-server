"""In-memory twin of ``db/timeline_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from quant_signal.domain.models import MarketStockDay
from quant_signal.domain.timeline import TimelinePrices
from quant_signal.infrastructure.db.timeline_repository import MARKET_MEAN_MAX_MOVE


class MemoryTimelineMixin:
    # ``_market_rows`` comes from ``MemoryQuantRepository``.
    _market_rows: Callable[[str | None, date | None], list[MarketStockDay]]

    async def timeline_prices(
        self, symbols: list[str], start: date, as_of: date
    ) -> TimelinePrices:
        wanted = {s.upper() for s in symbols}
        stock: dict[str, list[tuple[date, float, float]]] = {}
        sums: dict[date, list[float]] = {}
        for row in sorted(self._market_rows(None, as_of), key=lambda r: r.trading_date):
            if row.trading_date < start:
                continue
            if row.symbol in wanted:
                stock.setdefault(row.symbol, []).append((row.trading_date, row.close, row.change))
            previous = row.close - row.change
            if previous > 0 and abs(row.change) <= MARKET_MEAN_MAX_MOVE * previous:
                sums.setdefault(row.trading_date, []).append(row.change / previous)
        market = {day: sum(v) / len(v) for day, v in sums.items()}
        return TimelinePrices(stock=stock, market=dict(sorted(market.items())))

    async def timeline_names(self, symbols: list[str], as_of: date) -> dict[str, str]:
        wanted = {s.upper() for s in symbols}
        newest: dict[str, MarketStockDay] = {}
        for row in self._market_rows(None, as_of):
            if row.symbol in wanted and (
                row.symbol not in newest or row.trading_date > newest[row.symbol].trading_date
            ):
                newest[row.symbol] = row
        return {symbol: row.name for symbol, row in newest.items()}
