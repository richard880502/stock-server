"""Reads the stored foreign TXO positions and index closes for the option-tilt indicator."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from quant_signal.application.data_sync import TAIPEI
from quant_signal.domain.derivatives import OptionsInstitutionalDay
from quant_signal.domain.market_position import IndexClose
from quant_signal.domain.options_tilt import OptionsTilt, options_tilt


class OptionsTiltRepository(Protocol):
    async def options_institutional_history(
        self, investor: str, as_of: datetime
    ) -> list[OptionsInstitutionalDay]: ...

    async def list_index_closes(self, market: str, *, end: date) -> list[IndexClose]: ...


class OptionsTiltService:
    def __init__(self, repository: OptionsTiltRepository) -> None:
        self.repository = repository

    async def get(self, *, now: datetime) -> OptionsTilt:
        rows = await self.repository.options_institutional_history("foreign", now)
        net: dict[date, dict[str, int]] = {}
        for row in rows:
            value = row.buy_oi_value_ntd_k - row.sell_oi_value_ntd_k
            net.setdefault(row.trading_date, {})[row.call_put] = value
        positions = [
            (day, sides["CALL"], sides["PUT"])
            for day, sides in sorted(net.items())
            if len(sides) == 2
        ]
        closes = await self.repository.list_index_closes("TW", end=now.astimezone(TAIPEI).date())
        return options_tilt(positions, {row.trading_date: row.close for row in closes})
