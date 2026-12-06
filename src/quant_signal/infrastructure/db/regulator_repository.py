"""Postgres storage for the regulator notices, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_regulator.MemoryRegulatorMixin``. Helpers are prefixed ``_rg_``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from sqlalchemy import and_, func, literal_column, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.regulator import RegulatorNotice
from quant_signal.infrastructure.db.regulator_models import RegulatorNoticeRow

_RG_CHUNK = 500
_RG_FIELDS = tuple(RegulatorNotice.model_fields)


def _rg_notice(row: RegulatorNoticeRow, cutoff: datetime | None = None) -> RegulatorNotice:
    notice = RegulatorNotice.model_validate({name: getattr(row, name) for name in _RG_FIELDS})
    if cutoff is not None and notice.symbols_matched_at and notice.symbols_matched_at > cutoff:
        notice.symbols = []  # the link did not exist yet as of the cutoff
    return notice


class RegulatorRepositoryMixin:
    session: AsyncSession

    async def upsert_regulator_notices(self, items: list[RegulatorNotice]) -> int:
        written = 0
        cls = RegulatorNoticeRow
        for offset in range(0, len(items), _RG_CHUNK):
            chunk = items[offset : offset + _RG_CHUNK]
            statement = insert(cls).values([item.model_dump(mode="python") for item in chunk])
            # a stored notice is never touched: its link was decided when it was first stored
            statement = statement.on_conflict_do_nothing(constraint="uq_regulator_notice")
            # ``do nothing`` returns only the rows that were inserted
            result = await self.session.execute(statement.returning(literal_column("1")))
            written += len(result.all())
        await self.session.commit()
        return written

    async def known_regulator_notices(
        self, items: list[RegulatorNotice]
    ) -> set[tuple[str, str, str]]:
        cls = RegulatorNoticeRow
        keys = sorted({(i.source, i.kind, i.external_id) for i in items})
        known: set[tuple[str, str, str]] = set()
        for offset in range(0, len(keys), _RG_CHUNK):
            chunk = keys[offset : offset + _RG_CHUNK]
            rows = await self.session.execute(
                select(cls.source, cls.kind, cls.external_id).where(
                    tuple_(cls.source, cls.kind, cls.external_id).in_(chunk)
                )
            )
            known.update((a, b, c) for a, b, c in rows.all())
        return known

    async def rematch_regulator_symbols(
        self, match: Callable[[RegulatorNotice], list[str]], at: datetime
    ) -> tuple[int, int]:
        cls = RegulatorNoticeRow
        rows = (await self.session.execute(select(cls).where(cls.kind == "penalty"))).scalars()
        examined = changed = 0
        for row in rows.all():
            examined += 1
            symbols = match(_rg_notice(row))
            if symbols != list(row.symbols):
                await self.session.execute(
                    update(cls)
                    .where(cls.id == row.id)
                    .values(symbols=symbols, symbols_matched_at=at)
                )
                changed += 1
        await self.session.commit()
        return examined, changed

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
                statement = statement.where(
                    and_(
                        cls.symbols.overlap([s.upper() for s in symbols]),
                        cls.symbols_matched_at <= cutoff,
                    )
                )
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
                        # code-point order, independent of the database's collation
                        cls.kind.collate("C").desc(),
                        cls.external_id.collate("C").desc(),
                    )
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return [_rg_notice(row, cutoff) for row in rows], total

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
