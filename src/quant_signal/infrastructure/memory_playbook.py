"""In-memory twin of ``db/playbook_repository.py`` (tests and demo mode).

Every method runs without awaiting inside its body, so on one event loop each is atomic.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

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
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.playbook_models import (
    PlaybookDayRow,
    PlaybookDebateRow,
    PlaybookHoldingRow,
    PlaybookTradeRow,
)


def _pb_trade_key(trade: PlaybookTradeRecord) -> tuple[str, int, str, str, date, str]:
    return (
        trade.rulebook_id,
        trade.version,
        trade.setup,
        trade.symbol,
        trade.review_date,
        trade.book,
    )


def _pb_order(trade: PlaybookTradeRecord) -> tuple[str, str, str, str, int]:
    return trade.setup, trade.symbol, trade.book, trade.rulebook_id, trade.version


class MemoryPlaybookMixin:
    """Expects ``self.usage`` (the usage counters of the memory repository)."""

    usage: dict[tuple[UUID, str, date], int]

    @property
    def playbook_days(self) -> dict[tuple[str, int, date], PlaybookDay]:
        return self.__dict__.setdefault("_playbook_days", {})

    @property
    def playbook_trades(self) -> dict[UUID, PlaybookTradeRecord]:
        return self.__dict__.setdefault("_playbook_trades", {})

    @property
    def playbook_stats(self) -> dict[tuple[str, int, str, UUID, int], PlaybookStats]:
        return self.__dict__.setdefault("_playbook_stats", {})

    @property
    def playbook_holdings(self) -> dict[tuple[UUID, str], Holding]:
        return self.__dict__.setdefault("_playbook_holdings", {})

    @property
    def playbook_debates(self) -> dict[UUID, PlaybookDebateRecord]:
        return self.__dict__.setdefault("_playbook_debates", {})

    # ------------------------------------------------------------------ daily payloads

    async def save_playbook_day(self, day: PlaybookDay) -> None:
        enforce_column_limits(PlaybookDayRow, day.model_dump())
        key = (day.rulebook_id, day.version, day.trading_date)
        self.playbook_days[key] = day.model_copy(deep=True)

    async def get_playbook_day(
        self, rulebook_id: str, version: int, trading_date: date
    ) -> PlaybookDay | None:
        found = self.playbook_days.get((rulebook_id, version, trading_date))
        return None if found is None else found.model_copy(deep=True)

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
        found = sorted(
            (
                day
                for day in self.playbook_days.values()
                if day.rulebook_id == rulebook_id
                and day.version == version
                and (since is None or day.trading_date >= since)
                and (until is None or day.trading_date <= until)
            ),
            key=lambda day: day.trading_date,
            reverse=True,
        )
        return [day.model_copy(deep=True) for day in found[:limit]]

    async def first_playbook_day(self, rulebook_id: str, version: int) -> date | None:
        found = await self.list_playbook_days(rulebook_id, version)
        return found[-1].trading_date if found else None

    # ------------------------------------------------------------------ the three books

    async def add_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        enforce_column_limits(PlaybookTradeRow, trade.model_dump())
        key = _pb_trade_key(trade)
        if any(_pb_trade_key(stored) == key for stored in self.playbook_trades.values()):
            return False
        if trade.id in self.playbook_trades:
            raise ValueError(f"playbook trade {trade.id} already exists")
        self.playbook_trades[trade.id] = trade.model_copy(deep=True)
        return True

    async def update_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        stored = self.playbook_trades.get(trade.id)
        if stored is None:
            return False
        enforce_column_limits(PlaybookTradeRow, trade.model_dump())
        changed = trade.model_copy(deep=True)
        self.playbook_trades[trade.id] = stored.model_copy(
            update={name: getattr(changed, name) for name in TRADE_MUTABLE_FIELDS}
        )
        return True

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
        wanted = {
            "rulebook_id": rulebook_id,
            "version": version,
            "setup": setup,
            "state": state,
            "book": book,
            "symbol": symbol,
        }
        found = sorted(
            (
                trade
                for trade in self.playbook_trades.values()
                if all(v is None or getattr(trade, name) == v for name, v in wanted.items())
            ),
            key=_pb_order,
        )
        found.sort(key=lambda trade: trade.review_date, reverse=True)
        page = found[offset:] if limit is None else found[offset : offset + limit]
        return [trade.model_copy(deep=True) for trade in page], len(found)

    async def list_playbook_results(
        self,
        *,
        rulebook_id: str | None = None,
        version: int | None = None,
        setup: str | None = None,
        book: Book | None = None,
    ) -> list[PlaybookTrade]:
        found, _ = await self.list_playbook_trades(
            rulebook_id=rulebook_id, version=version, setup=setup, book=book
        )
        return [trade.public() for trade in found]

    async def list_unfinished_playbook_trades(self) -> list[PlaybookTradeRecord]:
        found = sorted(
            (t for t in self.playbook_trades.values() if t.state in UNFINISHED_STATES),
            key=lambda trade: (trade.review_date, _pb_order(trade)),
        )
        return [trade.model_copy(deep=True) for trade in found]

    # ------------------------------------------------------------------ statistics

    async def save_playbook_stats(self, stats: PlaybookStats) -> None:
        key = (
            stats.rulebook_id,
            stats.version,
            stats.spec_hash,
            stats.batch,
            stats.stats_version,
        )
        self.playbook_stats[key] = stats.model_copy(deep=True)

    async def get_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        batch: UUID,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        found = self.playbook_stats.get((rulebook_id, version, spec_hash, batch, stats_version))
        return None if found is None else found.model_copy(deep=True)

    async def latest_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        found = [
            stats
            for stats in self.playbook_stats.values()
            if (stats.rulebook_id, stats.version, stats.spec_hash, stats.stats_version)
            == (rulebook_id, version, spec_hash, stats_version)
        ]
        if not found:
            return None
        return max(found, key=lambda s: (s.computed_at, s.batch)).model_copy(deep=True)

    # ------------------------------------------------------------------ holdings

    async def list_playbook_holdings(self, user_id: UUID) -> list[Holding]:
        return [
            holding.model_copy()
            for (owner, _), holding in sorted(
                self.playbook_holdings.items(), key=lambda item: item[0][1]
            )
            if owner == user_id
        ]

    async def get_playbook_holding(self, user_id: UUID, symbol: str) -> Holding | None:
        found = self.playbook_holdings.get((user_id, symbol))
        return None if found is None else found.model_copy()

    async def save_playbook_holding(self, holding: Holding) -> None:
        enforce_column_limits(PlaybookHoldingRow, holding.model_dump())
        self.playbook_holdings[(holding.user_id, holding.symbol)] = holding.model_copy()

    async def delete_playbook_holding(self, user_id: UUID, symbol: str) -> bool:
        return self.playbook_holdings.pop((user_id, symbol), None) is not None

    # ------------------------------------------------------------------ debates

    async def start_playbook_debate(
        self, record: PlaybookDebateRecord, *, stale_before: datetime
    ) -> tuple[PlaybookDebateRecord, bool]:
        enforce_column_limits(PlaybookDebateRow, record.model_dump())

        def key(item: PlaybookDebateRecord) -> tuple[str, date, str, str, str]:
            return (
                item.symbol,
                item.as_of,
                item.evidence_hash,
                item.prompt_version,
                item.model,
            )

        stored = next((d for d in self.playbook_debates.values() if key(d) == key(record)), None)
        if stored is not None:
            stale = stored.status == "running" and stored.started_at < stale_before
            if stored.status != "failed" and not stale:
                return stored.model_copy(deep=True), False
            record = record.model_copy(update={"id": stored.id, "tokens": stored.tokens})
        self.playbook_debates[record.id] = record.model_copy(deep=True)
        return record.model_copy(deep=True), True

    async def get_playbook_debate(self, debate_id: UUID) -> PlaybookDebateRecord | None:
        found = self.playbook_debates.get(debate_id)
        return None if found is None else found.model_copy(deep=True)

    async def latest_playbook_debate(
        self,
        symbol: str,
        *,
        as_of: date | None = None,
        status: DebateStatus | None = None,
        key: tuple[str, str, str] | None = None,
    ) -> PlaybookDebateRecord | None:
        found = [
            debate
            for debate in self.playbook_debates.values()
            if debate.symbol == symbol
            and (as_of is None or debate.as_of == as_of)
            and (status is None or debate.status == status)
            and (key is None or (debate.evidence_hash, debate.prompt_version, debate.model) == key)
            and not (debate.status == "failed" and debate.error is None)
        ]
        if not found:
            return None
        newest = max(found, key=lambda d: (d.as_of, d.started_at, d.id))
        return newest.model_copy(deep=True)

    async def count_playbook_debate_starts(self, since: datetime) -> int:
        return sum(
            started >= since
            for d in self.playbook_debates.values()
            for started in debate_start_times(d.status, d.error, d.started_at, d.tokens)
        )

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
        stored = self.playbook_debates.get(debate_id)
        if stored is None or stored.started_at != started_at:
            return False
        changed = stored.model_copy(
            update={
                "status": status,
                "stage": stage,
                "payload": payload,
                "tokens": tokens,
                "seconds": seconds,
                "finished_at": finished_at,
                "error": error,
            }
        )
        enforce_column_limits(PlaybookDebateRow, changed.model_dump())
        self.playbook_debates[debate_id] = changed.model_copy(deep=True)
        return True

    # ------------------------------------------------------------------ quota

    async def refund_usage(self, user_id: UUID, action: str, day: date) -> int:
        key = (user_id, action, day)
        count = self.usage.get(key, 0)
        if count > 0:
            count -= 1
            self.usage[key] = count
        return count
