"""PostgreSQL storage of the daily index closes."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from quant_signal.domain.market_position import IndexClose
from quant_signal.infrastructure.db.models import IndexDailyRow


class IndexRepositoryMixin:
    async def save_index_closes(self, rows: list[IndexClose]) -> None:
        if not rows:
            return
        statement = insert(IndexDailyRow).values([row.model_dump() for row in rows])
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=["market", "trading_date"],
                # A corrected close replaces the stored one; the first known time stays.
                set_={
                    "close": statement.excluded.close,
                    "source": statement.excluded.source,
                    "fetched_at": func.now(),
                },
            )
        )
        await self.session.commit()

    async def list_index_closes(self, market: str, *, end: date) -> list[IndexClose]:
        statement = (
            select(IndexDailyRow)
            .where(IndexDailyRow.market == market, IndexDailyRow.trading_date <= end)
            .order_by(IndexDailyRow.trading_date)
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return [
            IndexClose(
                market=row.market,
                trading_date=row.trading_date,
                close=row.close,
                source=row.source,
                available_at=row.available_at,
            )
            for row in rows
        ]

    async def latest_index_close_date(self, market: str) -> date | None:
        return await self.session.scalar(
            select(func.max(IndexDailyRow.trading_date)).where(IndexDailyRow.market == market)
        )
