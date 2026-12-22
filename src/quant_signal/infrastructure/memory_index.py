"""In-memory twin of ``db/index_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from datetime import date

from quant_signal.domain.market_position import IndexClose


class MemoryIndexMixin:
    index_closes: dict[tuple[str, date], IndexClose]

    async def save_index_closes(self, rows: list[IndexClose]) -> None:
        for row in rows:
            key = (row.market, row.trading_date)
            stored = self.index_closes.get(key)
            if stored is not None:
                row = row.model_copy(update={"available_at": stored.available_at})
            self.index_closes[key] = row

    async def list_index_closes(self, market: str, *, end: date) -> list[IndexClose]:
        return [
            row
            for key, row in sorted(self.index_closes.items())
            if key[0] == market and key[1] <= end
        ]

    async def latest_index_close_date(self, market: str) -> date | None:
        return max((day for name, day in self.index_closes if name == market), default=None)
