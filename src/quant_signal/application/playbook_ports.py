"""Storage contract of the playbook (進出場建議).

Postgres (``infrastructure/db/playbook_repository.py``) and in-memory
(``infrastructure/memory_playbook.py``) twins implement the same behaviour; both are mixed into
the quant repositories, so a service typed with ``PlaybookRepository`` accepts either. Every
writer commits its own work. Readers return copies: changing one changes nothing stored.

The screener, market and price readers the playbook also needs are the existing ones on
``QuantRepository``; they are not repeated here.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from quant_signal.domain.playbook import (
    STATS_VERSION,
    Book,
    DebateStage,
    DebateStatus,
    Holding,
    PlaybookDay,
    PlaybookDebateRecord,
    PlaybookStats,
    PlaybookTradeRecord,
    TradeState,
)

# The fields of a stored trade that may change after it is recorded. The rest (identity, name,
# the rulebook, evidence and promised odds of that day) is what was said then.
TRADE_MUTABLE_FIELDS = (
    "state",
    "signal_date",
    "entry_date",
    "entry_close",
    "exit_date",
    "exit_close",
    "exit_reason",
    "net_return_pct",
    "baseline_pct",
    "index_return_pct",
    "mae_pct",
    "sessions",
    "note",
    "progress",
)
UNFINISHED_STATES: tuple[TradeState, ...] = ("pending", "open")


class PlaybookRepository(Protocol):
    # ------------------------------------------------------------------ daily payloads

    async def save_playbook_day(self, day: PlaybookDay) -> None:
        """Insert or replace the row of (rulebook_id, version, trading_date): a day computed
        with incomplete data may be computed again."""
        ...

    async def get_playbook_day(
        self, rulebook_id: str, version: int, trading_date: date
    ) -> PlaybookDay | None: ...

    async def latest_playbook_day(self, rulebook_id: str, version: int) -> PlaybookDay | None:
        """The row with the newest trading_date."""
        ...

    async def list_playbook_days(
        self,
        rulebook_id: str,
        version: int,
        *,
        since: date | None = None,
        until: date | None = None,
        limit: int | None = None,
    ) -> list[PlaybookDay]:
        """Rows with ``since <= trading_date <= until``, newest first."""
        ...

    async def first_playbook_day(self, rulebook_id: str, version: int) -> date | None:
        """The oldest recorded trading_date (the fallback of ``active_since``)."""
        ...

    # ------------------------------------------------------------------ the three books

    async def add_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        """Insert. False, changing nothing, when a trade with the same (rulebook_id, version,
        setup, symbol, review_date, book) exists."""
        ...

    async def update_playbook_trade(self, trade: PlaybookTradeRecord) -> bool:
        """Write the ``TRADE_MUTABLE_FIELDS`` of the trade with this id; everything else of the
        stored row is kept. False when there is no such trade."""
        ...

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
        """Matching trades (None = no filter), newest review_date first, then setup, symbol,
        book, rulebook_id, version; with the number of matches before ``limit``/``offset``."""
        ...

    async def list_unfinished_playbook_trades(self) -> list[PlaybookTradeRecord]:
        """Every ``pending`` or ``open`` trade of every rulebook and version (a replaced
        version's trades finish under the rules stored on them), oldest review_date first."""
        ...

    # ------------------------------------------------------------------ statistics

    async def save_playbook_stats(self, stats: PlaybookStats) -> None:
        """Insert or replace the row of (rulebook_id, version, spec_hash, batch,
        stats_version)."""
        ...

    async def get_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        batch: UUID,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        """The result of exactly this key (the worker's "already computed?" check)."""
        ...

    async def latest_playbook_stats(
        self,
        rulebook_id: str,
        version: int,
        spec_hash: str,
        stats_version: int = STATS_VERSION,
    ) -> PlaybookStats | None:
        """The most recently computed result of these rules on any batch (what is served
        while a newer batch is still being computed)."""
        ...

    # ------------------------------------------------------------------ holdings

    async def list_playbook_holdings(self, user_id: UUID) -> list[Holding]:
        """The user's holdings ordered by symbol."""
        ...

    async def get_playbook_holding(self, user_id: UUID, symbol: str) -> Holding | None: ...

    async def save_playbook_holding(self, holding: Holding) -> None:
        """Insert or replace the row of (user_id, symbol)."""
        ...

    async def delete_playbook_holding(self, user_id: UUID, symbol: str) -> bool:
        """True when there was one."""
        ...

    # ------------------------------------------------------------------ debates

    async def start_playbook_debate(
        self, record: PlaybookDebateRecord, *, stale_before: datetime
    ) -> tuple[PlaybookDebateRecord, bool]:
        """Claim a debate key atomically. ``(stored, True)`` means the caller must run it:
        the key was new, its last run ``failed``, or it has been ``running`` since before
        ``stale_before``; the row (keeping its first id) takes the given record's fields.
        ``(existing, False)`` means someone else is running it or it is already done."""
        ...

    async def get_playbook_debate(self, debate_id: UUID) -> PlaybookDebateRecord | None: ...

    async def latest_playbook_debate(
        self, symbol: str, *, as_of: date | None = None
    ) -> PlaybookDebateRecord | None:
        """The symbol's debate with the newest (as_of, started_at), of that date if given."""
        ...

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
        """Write the progress of the run that claimed the row at ``started_at`` (all the listed
        fields, None included). False when the row was claimed again since, so an abandoned
        run cannot overwrite its successor."""
        ...

    # ------------------------------------------------------------------ quota

    async def refund_usage(self, user_id: UUID, action: str, day: date) -> int:
        """Give back one use counted by ``consume_usage``, never going below zero; returns
        the count left."""
        ...
