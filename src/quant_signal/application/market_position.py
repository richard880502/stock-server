"""Reads the stored index closes and computes where the market stands."""

from __future__ import annotations

from datetime import date

from quant_signal.application.index_ports import IndexCloseRepository
from quant_signal.domain.market_position import IndexMarket, MarketPosition
from quant_signal.quant.market_position import market_position


class MarketPositionService:
    def __init__(self, repository: IndexCloseRepository) -> None:
        self.repository = repository

    async def position(self, market: IndexMarket, *, as_of: date) -> MarketPosition:
        rows = await self.repository.list_index_closes(market, end=as_of)
        return market_position(market, [(row.trading_date, row.close) for row in rows])
