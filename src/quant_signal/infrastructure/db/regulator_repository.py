"""Postgres storage for the regulator notices, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_regulator.MemoryRegulatorMixin``. Helpers are prefixed ``_rg_``.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import case, func, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.regulator import RegulatorNotice
from quant_signal.infrastructure.db.regulator_models import RegulatorNoticeRow

_RG_CHUNK = 500
_RG_FIELDS = tuple(RegulatorNotice.model_fields)


def _rg_notice(row: RegulatorNoticeRow) -> RegulatorNotice:
    return RegulatorNotice.model_validate({name: getattr(row, name) for name in _RG_FIELDS})


class RegulatorRepositoryMixin:
    session: AsyncSession

    async def upsert_regulator_notices(self, items: list[RegulatorNotice]) -> int:
        written = 0
        cls = RegulatorNoticeRow
        for offset in range(0, len(items), _RG_CHUNK):
            chunk = items[offset : offset + _RG_CHUNK]
            statement = insert(cls).values([item.model_dump(mode="python") for item in chunk])
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                constraint="uq_regulator_notice",
                # nothing but an empty symbol list is ever filled in later
                set_={
                    "symbols": case(
                        (func.cardinality(cls.symbols) == 0, excluded.symbols),
                        else_=cls.symbols,
                    )
                },
            )
            # ``xmax = 0`` is true only for a freshly inserted row (an update sets it).
            result = await self.session.execute(statement.returning(literal_column("(xmax = 0)")))
            written += sum(1 for row in result.all() if row[0])
        await self.session.commit()
        return written

    @staticmethod
    def _rg_visible(statement, as_of: date, cutoff: datetime, start: date | None, end: date | None):
        cls = RegulatorNoticeRow
        last = min(end, as_of) if end is not None else as_of
        statement = statement.where(cls.published_on <= last, cls.first_seen_at <= cutoff)
        if start is not None:
            statement = statement.where(cls.published_on >= start)
        return statement

    async def list_regulator_notices(
        self,
        *,
        as_of: date,
        cutoff: datetime,
        kind: str | None = None,
        symbols: list[str] | None = None,
        start: date | None = None,
        end: date | None = None,
        limit: int,
        offset: int = 0,
    ) -> tuple[list[RegulatorNotice], int]:
        cls = RegulatorNoticeRow

        def narrowed(statement):
            statement = self._rg_visible(statement, as_of, cutoff, start, end)
            if kind is not None:
                statement = statement.where(cls.kind == kind)
            if symbols is not None:
                statement = statement.where(cls.symbols.overlap([s.upper() for s in symbols]))
            return statement

        total = (
            await self.session.execute(narrowed(select(func.count()).select_from(cls)))
        ).scalar_one()
        rows = (
            (
                await self.session.execute(
                    narrowed(select(cls))
                    .order_by(
                        cls.published_on.desc(),
                        cls.first_seen_at.desc(),
                        cls.kind.desc(),
                        cls.external_id.desc(),
                    )
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return [_rg_notice(row) for row in rows], total

    async def regulator_daily_counts(
        self,
        *,
        as_of: date,
        cutoff: datetime,
        start: date,
        end: date,
        kind: str | None = None,
    ) -> list[tuple[date, str, int]]:
        cls = RegulatorNoticeRow
        statement = select(cls.published_on, cls.kind, func.count()).group_by(
            cls.published_on, cls.kind
        )
        statement = self._rg_visible(statement, as_of, cutoff, start, end)
        if kind is not None:
            statement = statement.where(cls.kind == kind)
        rows = (await self.session.execute(statement.order_by(cls.published_on, cls.kind))).all()
        return [(day, name, count) for day, name, count in rows]

    async def regulator_extent(self, cutoff: datetime) -> tuple[datetime | None, datetime | None]:
        cls = RegulatorNoticeRow
        row = (
            await self.session.execute(
                select(func.min(cls.first_seen_at), func.max(cls.first_seen_at)).where(
                    cls.first_seen_at <= cutoff
                )
            )
        ).one()
        return row[0], row[1]
