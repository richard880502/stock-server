"""Postgres storage for AI advice and its outcomes, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_advice.MemoryAdviceMixin``. Helpers are prefixed ``_advice_``.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import exists, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from quant_signal.domain.advice import AdviceOutcome, AdviceRecord
from quant_signal.infrastructure.db.advice_models import AdviceOutcomeRow, AdviceRow

_ADVICE_CHUNK = 400
_ADVICE_FIELDS = tuple(name for name in AdviceRecord.model_fields if name != "evidence")
_OUTCOME_FIELDS = tuple(AdviceOutcome.model_fields)


def _advice_chunks(items: list, size: int = _ADVICE_CHUNK):
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _advice_record(row: AdviceRow, *, with_evidence: bool) -> AdviceRecord:
    values = {name: getattr(row, name) for name in _ADVICE_FIELDS}
    # A deferred column must not be touched: reading it would lazy-load inside async code.
    values["evidence"] = dict(row.evidence) if with_evidence and row.evidence is not None else None
    return AdviceRecord(**values)


def _advice_outcome(row: AdviceOutcomeRow) -> AdviceOutcome:
    return AdviceOutcome(**{name: getattr(row, name) for name in _OUTCOME_FIELDS})


class AdviceRepositoryMixin:
    """Expects ``self.session``; every writer commits its own work."""

    session: AsyncSession

    async def save_advice(self, record: AdviceRecord) -> None:
        """Runs on the request's own session after the advice was given, so it must neither
        trip over an earlier failed statement nor leave a failure behind: it first clears a
        failed transaction, and it rolls back on any error of its own before re-raising."""
        await self._advice_clear_failed_transaction()
        try:
            if await self.session.get(AdviceRow, record.id) is not None:
                raise ValueError(f"advice {record.id} already exists")
            self.session.add(AdviceRow(**record.model_dump(mode="python")))
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def _advice_clear_failed_transaction(self) -> None:
        """Roll back when the open transaction has failed (Postgres then refuses every
        statement until a rollback). SQLAlchemy does not track a failed ``execute`` (the
        session stays ``is_active``), so a cheap ``SELECT 1`` tells. A healthy transaction is
        left alone: its reads are not lost."""
        if not self.session.in_transaction():
            return
        try:
            await self.session.execute(select(literal(1)))
        except SQLAlchemyError:
            await self.session.rollback()

    async def get_advice(self, advice_id: UUID) -> AdviceRecord | None:
        row = await self.session.get(AdviceRow, advice_id)
        return None if row is None else _advice_record(row, with_evidence=True)

    async def list_advice(
        self,
        *,
        kind: str | None = None,
        symbol: str | None = None,
        since: date | None = None,
        limit: int,
        offset: int = 0,
        owner_only_kinds: tuple[str, ...] = (),
        viewer_id: UUID | None = None,
    ) -> tuple[list[AdviceRecord], int]:
        conditions = []
        if owner_only_kinds:
            visible = AdviceRow.kind.not_in(owner_only_kinds)
            if viewer_id is not None:
                visible = or_(visible, AdviceRow.user_id == viewer_id)
            conditions.append(visible)
        if kind is not None:
            conditions.append(AdviceRow.kind == kind)
        if symbol is not None:
            conditions.append(func.upper(AdviceRow.symbol) == symbol.upper())
        if since is not None:
            conditions.append(AdviceRow.as_of >= since)
        total = (
            await self.session.execute(
                select(func.count()).select_from(AdviceRow).where(*conditions)
            )
        ).scalar_one()
        statement = (
            select(AdviceRow)
            .options(defer(AdviceRow.evidence))
            .where(*conditions)
            .order_by(AdviceRow.created_at.desc(), AdviceRow.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return [_advice_record(row, with_evidence=False) for row in rows], total

    async def list_advice_awaiting_outcomes(
        self,
        *,
        horizons: tuple[int, ...],
        limit: int,
        after: tuple[date, datetime, UUID] | None = None,
        since: date | None = None,
    ) -> list[AdviceRecord]:
        if not horizons:
            return []
        conditions = []
        if since is not None:
            conditions.append(AdviceRow.as_of >= since)
        if after is not None:
            conditions.append(
                tuple_(AdviceRow.as_of, AdviceRow.created_at, AdviceRow.id) > tuple(after)
            )
        missing = [
            ~exists().where(
                AdviceOutcomeRow.advice_id == AdviceRow.id,
                AdviceOutcomeRow.horizon == horizon,
                AdviceOutcomeRow.final.is_(True),
            )
            for horizon in horizons
        ]
        statement = (
            select(AdviceRow)
            .options(defer(AdviceRow.evidence))
            .where(or_(*missing), *conditions)
            .order_by(AdviceRow.as_of, AdviceRow.created_at, AdviceRow.id)
            .limit(limit)
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return [_advice_record(row, with_evidence=False) for row in rows]

    async def set_advice_reference_close(self, advice_id: UUID, close: float) -> None:
        await self.session.execute(
            update(AdviceRow).where(AdviceRow.id == advice_id).values(reference_close=close)
        )
        await self.session.commit()

    async def upsert_advice_outcomes(self, outcomes: list[AdviceOutcome]) -> None:
        if not outcomes:
            return
        known: set[UUID] = set()
        wanted = list({outcome.advice_id for outcome in outcomes})
        for chunk in _advice_chunks(wanted):
            statement = select(AdviceRow.id).where(AdviceRow.id.in_(chunk))
            known.update((await self.session.execute(statement)).scalars())
        for outcome in outcomes:
            if outcome.advice_id not in known:
                raise ValueError(f"no advice {outcome.advice_id}")
        # One row per key in a statement: within the batch a later row wins, except that a
        # final row is never replaced by one that is not final (as in the stored rule).
        latest: dict[tuple[UUID, int], AdviceOutcome] = {}
        for outcome in outcomes:
            key = (outcome.advice_id, outcome.horizon)
            kept = latest.get(key)
            if kept is not None and kept.final and not outcome.final:
                continue
            latest[key] = outcome
        for chunk in _advice_chunks(list(latest.values()), 100):
            values = [outcome.model_dump(mode="python") for outcome in chunk]
            statement = insert(AdviceOutcomeRow).values(values)
            changed = {
                name: getattr(statement.excluded, name)
                for name in _OUTCOME_FIELDS
                if name not in ("advice_id", "horizon")
            }
            statement = statement.on_conflict_do_update(
                index_elements=[AdviceOutcomeRow.advice_id, AdviceOutcomeRow.horizon],
                set_=changed,
                where=or_(AdviceOutcomeRow.final.is_(False), statement.excluded.final.is_(True)),
            )
            await self.session.execute(statement)
        await self.session.commit()

    async def list_advice_outcomes(self, advice_ids: list[UUID]) -> list[AdviceOutcome]:
        found: list[AdviceOutcome] = []
        for chunk in _advice_chunks(list(set(advice_ids))):
            statement = select(AdviceOutcomeRow).where(AdviceOutcomeRow.advice_id.in_(chunk))
            found.extend(
                _advice_outcome(row) for row in (await self.session.execute(statement)).scalars()
            )
        found.sort(key=lambda outcome: (str(outcome.advice_id), outcome.horizon))
        return found
