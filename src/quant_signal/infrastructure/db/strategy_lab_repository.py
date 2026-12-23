"""Postgres storage for the strategy lab, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_strategy_lab.MemoryStrategyLabMixin``. Helpers are prefixed ``_sl_``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.factor_study_ports import StoredSnapshot, StudyPostponed
from quant_signal.application.strategy_lab_ports import StrategyRunRecord
from quant_signal.infrastructure.db.strategy_lab_models import ScreenerPanelDayRow, StrategyRunRow

STALE_RUN_ERROR = "回測執行逾時，沒有完成，請重新送出"
_UNDEFINED_COLUMN = "42703"
_FIELDS = tuple(StrategyRunRecord.model_fields)


def _sl_record(row: StrategyRunRow) -> StrategyRunRecord:
    return StrategyRunRecord.model_validate({name: getattr(row, name) for name in _FIELDS})


class StrategyLabRepositoryMixin:
    """Expects ``self.session``; every writer commits its own work."""

    session: AsyncSession

    # ------------------------------------------------------------------ the panel

    async def save_panel_day(
        self,
        batch: UUID,
        version: str,
        day: date,
        payload: bytes,
        rows: int,
        now: datetime,
        *,
        definition: str | None = None,
        inputs: str | None = None,
    ) -> None:
        cls = ScreenerPanelDayRow
        values = {
            "batch": batch,
            "trading_date": day,
            "version": version,
            "row_count": rows,
            "payload": payload,
            "computed_at": now,
            "definition": definition,
            "inputs": inputs,
        }
        statement = insert(cls).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=[cls.batch, cls.trading_date],
            set_={
                key: value for key, value in values.items() if key not in ("batch", "trading_date")
            },
        )
        try:
            await self.session.execute(statement)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def stored_snapshots(self, definition: str) -> dict[date, StoredSnapshot]:
        cls = ScreenerPanelDayRow
        statement = (
            select(cls.trading_date, cls.batch, cls.inputs, cls.computed_at)
            .where(cls.definition == definition)
            .distinct(cls.trading_date)
            .order_by(cls.trading_date, cls.computed_at.desc(), cls.batch)
        )
        try:
            rows = await self.session.execute(statement)
        except ProgrammingError as exc:
            await self.session.rollback()
            if getattr(exc.orig, "sqlstate", None) != _UNDEFINED_COLUMN:
                raise
            raise StudyPostponed(
                "screener_panel_days lacks its columns: migration 0040 is not applied yet"
            ) from exc
        return {
            day: StoredSnapshot(batch, inputs or "", computed_at)
            for day, batch, inputs, computed_at in rows.all()
        }

    async def copy_panel_days(self, batch: UUID, sources: dict[date, UUID]) -> None:
        cls = ScreenerPanelDayRow
        by_source: dict[UUID, list[date]] = {}
        for day, source in sources.items():
            if source != batch:
                by_source.setdefault(source, []).append(day)
        columns = [column.name for column in cls.__table__.columns if column.name != "batch"]
        try:
            for source, days in by_source.items():
                chosen = select(
                    literal(batch, PGUUID(as_uuid=True)), *(getattr(cls, name) for name in columns)
                ).where(cls.batch == source, cls.trading_date.in_(days))
                await self.session.execute(
                    insert(cls)
                    .from_select(["batch", *columns], chosen)
                    .on_conflict_do_nothing(index_elements=[cls.batch, cls.trading_date])
                )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def panel_day_count(self, batch: UUID) -> int:
        cls = ScreenerPanelDayRow
        found = await self.session.scalar(select(func.count()).where(cls.batch == batch))
        return int(found or 0)

    async def panel_days(self, batch: UUID) -> list[date]:
        cls = ScreenerPanelDayRow
        rows = await self.session.execute(
            select(cls.trading_date).where(cls.batch == batch).order_by(cls.trading_date)
        )
        return [day for (day,) in rows.all()]

    async def load_panel_day(self, batch: UUID, day: date) -> bytes | None:
        cls = ScreenerPanelDayRow
        payload = await self.session.scalar(
            select(cls.payload).where(cls.batch == batch, cls.trading_date == day)
        )
        return None if payload is None else bytes(payload)

    async def prune_panel(self, keep_batch: UUID) -> int:
        cls = ScreenerPanelDayRow
        result = await self.session.execute(delete(cls).where(cls.batch != keep_batch))
        await self.session.commit()
        return result.rowcount or 0

    # ------------------------------------------------------------------ the runs

    async def create_strategy_run(self, run: StrategyRunRecord) -> None:
        try:
            self.session.add(StrategyRunRow(**run.model_dump(mode="python")))
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def get_strategy_run(self, user_id: UUID, run_id: UUID) -> StrategyRunRecord | None:
        row = await self.session.scalar(
            select(StrategyRunRow).where(
                StrategyRunRow.id == run_id, StrategyRunRow.user_id == user_id
            )
        )
        return None if row is None else _sl_record(row)

    async def list_strategy_runs(
        self, user_id: UUID, *, limit: int, offset: int
    ) -> tuple[list[StrategyRunRecord], int]:
        cls = StrategyRunRow
        total = await self.session.scalar(select(func.count()).where(cls.user_id == user_id))
        rows = await self.session.execute(
            select(cls)
            .where(cls.user_id == user_id)
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [_sl_record(row) for row in rows.scalars()], int(total or 0)

    async def count_active_strategy_runs(self, user_id: UUID) -> int:
        cls = StrategyRunRow
        found = await self.session.scalar(
            select(func.count()).where(
                cls.user_id == user_id, cls.status.in_(("queued", "running"))
            )
        )
        return int(found or 0)

    async def count_strategy_runs_since(self, user_id: UUID, since: datetime) -> int:
        cls = StrategyRunRow
        found = await self.session.scalar(
            select(func.count()).where(cls.user_id == user_id, cls.created_at >= since)
        )
        return int(found or 0)

    async def count_distinct_fingerprints(self, user_id: UUID) -> int:
        cls = StrategyRunRow
        found = await self.session.scalar(
            select(func.count(func.distinct(cls.fingerprint))).where(
                cls.user_id == user_id, cls.fingerprint.is_not(None)
            )
        )
        return int(found or 0)

    async def find_done_strategy_run(
        self, user_id: UUID, fingerprint: str, batch: UUID
    ) -> StrategyRunRecord | None:
        cls = StrategyRunRow
        row = await self.session.scalar(
            select(cls)
            .where(
                cls.user_id == user_id,
                cls.fingerprint == fingerprint,
                cls.panel_batch == batch,
                cls.status == "done",
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(1)
        )
        return None if row is None else _sl_record(row)

    async def find_active_strategy_run(
        self, user_id: UUID, fingerprint: str
    ) -> StrategyRunRecord | None:
        cls = StrategyRunRow
        row = await self.session.scalar(
            select(cls)
            .where(
                cls.user_id == user_id,
                cls.fingerprint == fingerprint,
                cls.status.in_(("queued", "running")),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(1)
        )
        return None if row is None else _sl_record(row)

    async def claim_strategy_run(self, now: datetime) -> StrategyRunRecord | None:
        cls = StrategyRunRow
        row = await self.session.scalar(
            select(cls)
            .where(cls.status == "queued")
            .order_by(cls.created_at, cls.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            await self.session.rollback()
            return None
        row.status = "running"
        row.started_at = now
        await self.session.commit()
        await self.session.refresh(row)
        return _sl_record(row)

    async def finish_strategy_run(
        self,
        run_id: UUID,
        *,
        now: datetime,
        panel_batch: UUID,
        result: dict[str, Any],
        verdict: dict[str, Any],
    ) -> None:
        cls = StrategyRunRow
        await self.session.execute(
            update(cls)
            .where(cls.id == run_id)
            .values(
                status="done",
                panel_batch=panel_batch,
                result=result,
                verdict=verdict,
                error=None,
                finished_at=now,
            )
        )
        await self.session.commit()

    async def fail_strategy_run(self, run_id: UUID, *, now: datetime, error: str) -> None:
        cls = StrategyRunRow
        await self.session.execute(
            update(cls)
            .where(cls.id == run_id)
            .values(status="failed", error=error[:500], finished_at=now)
        )
        await self.session.commit()

    async def recover_stale_strategy_runs(
        self, *, started_before: datetime, now: datetime
    ) -> tuple[int, int]:
        cls = StrategyRunRow
        stale = cls.status == "running", cls.started_at < started_before
        requeued = await self.session.execute(
            update(cls)
            .where(*stale, cls.requeues == 0)
            .values(status="queued", started_at=None, requeues=1)
        )
        failed = await self.session.execute(
            update(cls)
            .where(*stale, cls.requeues > 0)
            .values(status="failed", error=STALE_RUN_ERROR, finished_at=now)
        )
        await self.session.commit()
        return requeued.rowcount or 0, failed.rowcount or 0
