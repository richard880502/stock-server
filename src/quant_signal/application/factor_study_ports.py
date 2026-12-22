"""Storage contract for factor study reports (Postgres and in-memory twins)."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quant_signal.domain.factor_study import FactorStudyReport


class StudyPostponed(Exception):
    """A study run cannot go ahead now and should be tried again soon."""


@dataclass(frozen=True)
class InputStats:
    """What the input fingerprints need and no other read gives."""

    margin: dict[tuple[str, date], int]  # (market, trading date) -> stocks with a margin balance
    # per append-only input, the Taipei date its rows became visible -> how many
    published: dict[str, dict[date, int]]


@dataclass(frozen=True)
class StoredSnapshot:
    """A sample date's stored snapshot: where it is and what it was built from."""

    batch: UUID
    inputs: str  # ``factor_study_inputs.Fingerprint.text``
    computed_at: datetime


class FactorStudyRepository(Protocol):
    async def save_factor_study(self, report: FactorStudyReport) -> None:
        """Insert one report (the whole report is the stored payload)."""
        ...

    async def latest_factor_study(self, version: str) -> FactorStudyReport | None:
        """The report of ``version`` with the newest ``(as_of, computed_at)``."""
        ...

    async def prune_factor_studies(self, version: str, keep: int) -> int:
        """Keep the newest ``keep`` reports of ``version`` (same order as ``latest``) and
        delete the rest and every report of any other version; returns the rows deleted."""
        ...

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
        """Store (or replace) one sample date's snapshot of ``batch`` (the id of the report
        the run is building); commits on its own."""
        ...

    async def stored_snapshots(self, definition: str) -> dict[date, StoredSnapshot]:
        """Per date, the newest stored snapshot of any batch made with ``definition``;
        ``StudyPostponed`` when the store is not migrated for it yet."""
        ...

    def study_lock(self) -> AbstractAsyncContextManager[bool]:
        """Held for a whole run; yields False when another run holds it."""
        ...

    async def study_input_stats(self) -> InputStats: ...

    async def load_panel_day(self, batch: UUID, day: date) -> bytes | None: ...

    async def copy_panel_days(self, batch: UUID, sources: dict[date, UUID]) -> None:
        """Copy each date's snapshot from its source batch into ``batch`` (one transaction);
        a date already there is left as it is."""
        ...

    async def panel_day_count(self, batch: UUID) -> int:
        """How many dates are stored for ``batch``."""
        ...

    async def prune_panel(self, keep_batch: UUID) -> int:
        """Delete every stored date whose batch is not ``keep_batch``; returns rows deleted."""
        ...
