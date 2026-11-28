"""Postgres storage for the international linkage data."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.international import InternationalPoint
from quant_signal.infrastructure.db.international_models import InternationalDailyRow

_INTL_CHUNK = 500
_INTL_FIELDS = tuple(InternationalPoint.model_fields)


class InternationalRepositoryMixin:
    session: AsyncSession

    async def upsert_international_points(self, rows: list[InternationalPoint]) -> int:
        """Insert new ``(series, trade_date)`` rows; a published row is final, so a repeated
        key is ignored (never rewritten). Returns the rows actually written."""
        written = 0
        for offset in range(0, len(rows), _INTL_CHUNK):
            values = [row.model_dump(mode="python") for row in rows[offset : offset + _INTL_CHUNK]]
            statement = insert(InternationalDailyRow).values(values).on_conflict_do_nothing()
            written += (await self.session.execute(statement)).rowcount or 0
        await self.session.commit()
        return written

    async def international_points(
        self, as_of: datetime, per_series: int = 21
    ) -> dict[str, list[InternationalPoint]]:
        """Per series the newest ``per_series`` rows visible at ``as_of`` (``available_at <=``
        it), oldest first."""
        cls = InternationalDailyRow
        rank = (
            func.row_number()
            .over(partition_by=cls.series, order_by=cls.trade_date.desc())
            .label("intl_rank")
        )
        ranked = select(cls, rank).where(cls.available_at <= as_of).subquery()
        statement = (
            select(*(ranked.c[name] for name in _INTL_FIELDS))
            .where(ranked.c.intl_rank <= per_series)
            .order_by(ranked.c.series, ranked.c.trade_date)
        )
        out: dict[str, list[InternationalPoint]] = {}
        for row in (await self.session.execute(statement)).all():
            point = InternationalPoint.model_validate(dict(zip(_INTL_FIELDS, row, strict=True)))
            out.setdefault(point.series, []).append(point)
        return out
