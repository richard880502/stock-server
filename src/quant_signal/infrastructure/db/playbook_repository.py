"""Postgres storage for the playbook, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_playbook.MemoryPlaybookMixin``. Helpers are prefixed ``_pb_``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.playbook_ports import TRADE_MUTABLE_FIELDS, UNFINISHED_STATES
from quant_signal.domain.playbook import (
    STATS_VERSION,
    Book,
    DebateStage,
    DebateStatus,
    Holding,
    PlaybookDay,
    PlaybookDebateRecord,
    PlaybookStats,
    PlaybookTrade,
    PlaybookTradeRecord,
    TradeState,
    debate_start_times,
)
from quant_signal.infrastructure.db.models import UsageCounterRow
from quant_signal.infrastructure.db.playbook_models import (
    PlaybookDayRow,
    PlaybookDebateRow,
    PlaybookHoldingRow,
    PlaybookStatsRow,
    PlaybookTradeRow,
)


def _pb_record[Model: BaseModel](model: type[Model], row: Any) -> Model:
    return model.model_validate({name: getattr(row, name) for name in model.model_fields})


def _pb_values(record: BaseModel) -> dict[str, Any]:
    """Column values: dates and ids as objects, JSON columns as plain JSON values."""
    values = record.model_dump(mode="python")
    as_json = record.model_dump(mode="json")
    for name, value in values.items():
        if isinstance(value, (dict, list)):
            values[name] = as_json[name]
    return values


def _pb_where(**wanted: Any) -> list[Any]:
    """Equality filters on the trades table; None: no filter."""
    return [
        getattr(PlaybookTradeRow, name) == value
        for name, value in wanted.items()
        if value is not None
    ]


def _pb_trade_order() -> tuple[Any, ...]:
    """Within one review date. "C" collation: the same order as Python's, whatever the
    database locale."""
    cls = PlaybookTradeRow
    return (
        cls.setup.collate("C"),
        cls.symbol.collate("C"),
        cls.book.collate("C"),
        cls.rulebook_id.collate("C"),
        cls.version,
    )


class PlaybookRepositoryMixin:
    """Expects ``self.session``; every writer commits its own work."""

    session: AsyncSession

    async def _pb_write(self, statement: Any) -> Any:
        try:
            result = await self.session.execute(statement)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return result

    async def _pb_upsert(self, row: type, values: dict[str, Any]) -> None:
        keys = [column.name for column in row.__table__.primary_key]
        statement = insert(row).values(values)
        await self._pb_write(
            statement.on_conflict_do_update(
                index_elements=keys,
                set_={name: value for name, value in values.items() if name not in keys},
            )
        )

    # ------------------------------------------------------------------ daily payloads

    async def save_playbook_day(self, day: PlaybookDay) -> None:
        await self._pb_upsert(PlaybookDayRow, _pb_values(day))

    async def get_playbook_day(
        self, rulebook_id: str, version: int, trading_date: date
    ) -> PlaybookDay | None:
        cls = PlaybookDayRow
        row = await self.session.scalar(
            select(cls)
            .where(
                cls.rulebook_id == rulebook_id,
                cls.version == version,
                cls.trading_date == trading_date,
            )
            .execution_options(populate_existing=True)
        )
        return None if row is None else _pb_record(PlaybookDay, row)

    async def latest_playbook_day(self, rulebook_id: str, version: int) -> PlaybookDay | None:
        found = await self.list_playbook_days(rulebook_id, version, limit=1)
        return found[0] if found else None

    async def list_playbook_days(
        self,
        rulebook_id: str,
        version: int,
        *,
        since: date | None = None,
        until: date | None = None,
        limit: int | None = None,
    ) -> list[PlaybookDay]:
        cls = PlaybookDayRow
        statement = select(cls).where(cls.rulebook_id == rulebook_id, cls.version == version)
        if since is not None:
            statement = statement.where(cls.trading_date >= since)
        if until is not None:
            statement = statement.where(cls.trading_date <= until)
        rows = await self.session.execute(
            statement.order_by(cls.trading_date.desc())
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return [_pb_record(PlaybookDay, row) for row in rows.scalars()]

    async def first_playbook_day(self, rulebook_id: str, version: int) -> date | None:
        cls = PlaybookDayRow
        return await self.session.scalar(
            select(func.min(cls.trading_date)).where(
                cls.rulebook_id == rulebook_id, cls.version == version
            )
        )

    # ------------------------------------------------------------------ the three books

    async def add_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        cls = PlaybookTradeRow
        result = await self._pb_write(
            insert(cls)
            .values(_pb_values(trade))
            .on_conflict_do_nothing(constraint="uq_playbook_trades_key")
            .returning(cls.id)
        )
        return result.scalar_one_or_none() is not None

    async def update_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        cls = PlaybookTradeRow
        values = _pb_values(trade)
        result = await self._pb_write(
            update(cls)
            .where(cls.id == trade.id)
            .values({name: values[name] for name in TRADE_MUTABLE_FIELDS})
        )
        return bool(result.rowcount)

    async def list_playbook_trades(
        self,
        *,
        rulebook_id: str | None = None,
        version: int | None = None,
        setup: str | None = None,
        state: TradeState | None = None,
        book: Book | None = None,
        symbol: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[PlaybookTradeRecord], int]:
        cls = PlaybookTradeRow
        where = _pb_where(
            rulebook_id=rulebook_id,
            version=version,
            setup=setup,
            state=state,
            book=book,
            symbol=symbol,
        )
        total = await self.session.scalar(select(func.count()).select_from(cls).where(*where))
        rows = await self.session.execute(
            select(cls)
            .where(*where)
            .order_by(cls.review_date.desc(), *_pb_trade_order())
            .limit(limit)
            .offset(offset)
            .execution_options(populate_existing=True)
        )
        return [_pb_record(PlaybookTradeRecord, row) for row in rows.scalars()], int(total or 0)

    async def list_playbook_results(
        self,
        *,
        rulebook_id: str | None = None,
        version: int | None = None,
        setup: str | None = None,
        book: Book | None = None,
    ) -> list[PlaybookTrade]:
        cls = PlaybookTradeRow
        rows = await self.session.execute(
            select(*(getattr(cls, name) for name in PlaybookTrade.model_fields))
            .where(*_pb_where(rulebook_id=rulebook_id, version=version, setup=setup, book=book))
            .order_by(cls.review_date.desc(), *_pb_trade_order())
        )
        return [PlaybookTrade.model_validate(dict(row)) for row in rows.mappings()]

    async def list_unfinished_playbook_trades(self) -> list[PlaybookTradeRecord]:
        cls = PlaybookTradeRow
        rows = await self.session.execute(
            select(cls)
            .where(cls.state.in_(UNFINISHED_STATES))
            .order_by(cls.review_date, *_pb_trade_order())
            .execution_options(populate_existing=True)
        )
        return [_pb_record(PlaybookTradeRecord, row) for row in rows.scalars()]

    # ------------------------------------------------------------------ statistics

    async def save_playbook_stats(self, stats: PlaybookStats) -> None:
        values = stats.model_dump(mode="python", exclude={"setups"})
        values["payload"] = {"setups": stats.model_dump(mode="json")["setups"]}
        await self._pb_upsert(PlaybookStatsRow, values)

    @staticmethod
    def _pb_stats(row: PlaybookStatsRow) -> PlaybookStats:
        names = [name for name in PlaybookStats.model_fields if name != "setups"]
        return PlaybookStats.model_validate(
            {**{name: getattr(row, name) for name in names}, "setups": row.payload["setups"]}
        )

    async def get_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        batch: UUID,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        cls = PlaybookStatsRow
        row = await self.session.scalar(
            select(cls)
            .where(
                cls.rulebook_id == rulebook_id,
                cls.version == version,
                cls.spec_hash == spec_hash,
                cls.batch == batch,
                cls.stats_version == stats_version,
            )
            .execution_options(populate_existing=True)
        )
        return None if row is None else self._pb_stats(row)

    async def latest_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        cls = PlaybookStatsRow
        row = await self.session.scalar(
            select(cls)
            .where(
                cls.rulebook_id == rulebook_id,
                cls.version == version,
                cls.spec_hash == spec_hash,
                cls.stats_version == stats_version,
            )
            .order_by(cls.computed_at.desc(), cls.batch.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return None if row is None else self._pb_stats(row)

    # ------------------------------------------------------------------ holdings

    async def list_playbook_holdings(self, user_id: UUID) -> list[Holding]:
        cls = PlaybookHoldingRow
        rows = await self.session.execute(
            select(cls)
            .where(cls.user_id == user_id)
            .order_by(cls.symbol.collate("C"))
            .execution_options(populate_existing=True)
        )
        return [_pb_record(Holding, row) for row in rows.scalars()]

    async def get_playbook_holding(self, user_id: UUID, symbol: str) -> Holding | None:
        cls = PlaybookHoldingRow
        row = await self.session.scalar(
            select(cls)
            .where(cls.user_id == user_id, cls.symbol == symbol)
            .execution_options(populate_existing=True)
        )
        return None if row is None else _pb_record(Holding, row)

    async def save_playbook_holding(self, holding: Holding) -> None:
        await self._pb_upsert(PlaybookHoldingRow, _pb_values(holding))

    async def delete_playbook_holding(self, user_id: UUID, symbol: str) -> bool:
        cls = PlaybookHoldingRow
        result = await self._pb_write(
            delete(cls).where(cls.user_id == user_id, cls.symbol == symbol)
        )
        return bool(result.rowcount)

    # ------------------------------------------------------------------ debates

    async def start_playbook_debate(
        self, record: PlaybookDebateRecord, *, stale_before: datetime
    ) -> tuple[PlaybookDebateRecord, bool]:
        cls = PlaybookDebateRow
        values = _pb_values(record)
        key = ("symbol", "as_of", "evidence_hash", "prompt_version", "model")
        kept = ("id", "tokens", *key)
        statement = (
            insert(cls)
            .values(values)
            .on_conflict_do_update(
                constraint="uq_playbook_debates_key",
                set_={k: v for k, v in values.items() if k not in kept},
                where=or_(
                    cls.status == "failed",
                    and_(cls.status == "running", cls.started_at < stale_before),
                ),
            )
            .returning(cls.id)
        )
        claimed = (await self._pb_write(statement)).scalar_one_or_none() is not None
        row = await self.session.scalar(
            select(cls)
            .where(*(getattr(cls, name) == values[name] for name in key))
            .execution_options(populate_existing=True)
        )
        return _pb_record(PlaybookDebateRecord, row), claimed

    async def get_playbook_debate(self, debate_id: UUID) -> PlaybookDebateRecord | None:
        cls = PlaybookDebateRow
        row = await self.session.scalar(
            select(cls).where(cls.id == debate_id).execution_options(populate_existing=True)
        )
        return None if row is None else _pb_record(PlaybookDebateRecord, row)

    async def latest_playbook_debate(
        self,
        symbol: str,
        *,
        as_of: date | None = None,
        status: DebateStatus | None = None,
        key: tuple[str, str, str] | None = None,
    ) -> PlaybookDebateRecord | None:
        cls = PlaybookDebateRow
        statement = select(cls).where(
            cls.symbol == symbol, or_(cls.status != "failed", cls.error.is_not(None))
        )
        if as_of is not None:
            statement = statement.where(cls.as_of == as_of)
        if status is not None:
            statement = statement.where(cls.status == status)
        if key is not None:
            evidence_hash, prompt_version, model = key
            statement = statement.where(
                cls.evidence_hash == evidence_hash,
                cls.prompt_version == prompt_version,
                cls.model == model,
            )
        row = await self.session.scalar(
            statement.order_by(cls.as_of.desc(), cls.started_at.desc(), cls.id.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return None if row is None else _pb_record(PlaybookDebateRecord, row)

    async def count_playbook_debate_starts(self, since: datetime) -> int:
        cls = PlaybookDebateRow
        # An attempt since then means the row was claimed since then: ``started_at`` only grows.
        rows = await self.session.execute(
            select(cls.status, cls.error, cls.started_at, cls.tokens).where(
                cls.started_at >= since
            )
        )
        return sum(started >= since for row in rows for started in debate_start_times(*row))

    async def update_playbook_debate(
        self,
        debate_id: UUID,
        *,
        started_at: datetime,
        status: DebateStatus,
        stage: DebateStage,
        payload: dict[str, Any] | None = None,
        tokens: dict[str, Any] | None = None,
        seconds: float | None = None,
        finished_at: datetime | None = None,
        error: str | None = None,
    ) -> bool:
        cls = PlaybookDebateRow
        result = await self._pb_write(
            update(cls)
            .where(cls.id == debate_id, cls.started_at == started_at)
            .values(
                status=status,
                stage=stage,
                payload=payload,
                tokens=tokens,
                seconds=seconds,
                finished_at=finished_at,
                error=error,
            )
        )
        return bool(result.rowcount)

    # ------------------------------------------------------------------ quota

    async def refund_usage(self, user_id: UUID, action: str, day: date) -> int:
        cls = UsageCounterRow
        result = await self._pb_write(
            update(cls)
            .where(cls.user_id == user_id, cls.action == action, cls.day == day, cls.count > 0)
            .values(count=cls.count - 1)
            .returning(cls.count)
        )
        return result.scalar_one_or_none() or 0
