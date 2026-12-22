"""Storage and exchange contracts for the daily index closes (Postgres and in-memory twins)."""

from __future__ import annotations

from datetime import date
from typing import Protocol

from quant_signal.domain.market_position import IndexClose
from quant_signal.domain.models import FetchCoverage


class IndexCloseProvider(Protocol):
    async def fetch_index_closes(self, month: date) -> list[tuple[date, float]]:
        """``(trading date, close)`` of the calendar month holding ``month``; raises
        ``IndexReportRefused`` for an answer that is not that month's report."""
        ...


class IndexCloseRepository(Protocol):
    async def save_index_closes(self, rows: list[IndexClose]) -> None: ...

    async def list_index_closes(self, market: str, *, end: date) -> list[IndexClose]:
        """Every stored close of the index up to ``end``, oldest first."""
        ...

    async def latest_index_close_date(self, market: str) -> date | None: ...

    async def list_fetch_coverage(
        self, source: str, dataset: str, symbol: str, periods: list[str]
    ) -> dict[str, FetchCoverage]: ...

    async def record_fetch_coverage(self, entries: list[FetchCoverage]) -> None: ...
