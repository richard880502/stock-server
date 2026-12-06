"""Storage contract for factor study reports (Postgres and in-memory twins)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quant_signal.domain.factor_study import FactorStudyReport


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
    ) -> None:
        """Store (or replace) one sample date's snapshot of ``batch`` (the id of the report
        the run is building); commits on its own."""
        ...

    async def panel_day_count(self, batch: UUID) -> int:
        """How many dates are stored for ``batch``."""
        ...

    async def prune_panel(self, keep_batch: UUID) -> int:
        """Delete every stored date whose batch is not ``keep_batch``; returns rows deleted."""
        ...
