"""Storage contract for regulator notices (Postgres and in-memory twins)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Protocol

from quant_signal.domain.regulator import RegulatorNotice


class RegulatorRepository(Protocol):
    async def upsert_regulator_notices(self, items: list[RegulatorNotice]) -> int:
        """Insert items; a known ``(source, kind, external_id)`` is left exactly as it is
        (stamp, title, link, symbols). Returns rows inserted."""
        ...

    async def known_regulator_notices(
        self, items: list[RegulatorNotice]
    ) -> set[tuple[str, str, str]]:
        """``(source, kind, external_id)`` of the items already stored."""
        ...

    async def rematch_regulator_symbols(
        self, match: Callable[[RegulatorNotice], list[str]], at: datetime
    ) -> tuple[int, int]:
        """Maintenance: set each matched-kind row's symbols to ``match(row)``, overwriting (a
        link can be removed), and stamp ``symbols_matched_at = at`` on rows that changed.
        Returns ``(examined, changed)``."""
        ...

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
        """Newest first (``published_on``, ``first_seen_at``, then identity, descending) with
        the total before paging. Point in time: only rows published on or before ``as_of``
        and first held at or before ``cutoff``. A link made after ``cutoff`` is not shown and does
        not match ``symbols``. ``symbols``: rows linked to any of them."""
        ...

    async def regulator_daily_counts(
        self,
        *,
        as_of: date,
        cutoff: datetime,
        start: date,
        end: date,
        kind: str | None = None,
    ) -> list[tuple[date, str, int]]:
        """``(published_on, kind, count)`` of the visible rows, same visibility rule."""
        ...

    async def regulator_extent(self, cutoff: datetime) -> tuple[datetime | None, datetime | None]:
        """Oldest and newest ``first_seen_at`` among rows first held at or before ``cutoff``."""
        ...
