"""Storage contract of the strategy lab: stored runs and the stored screener history.

The panel writers (``save_panel_day``, ``prune_panel``, ``panel_day_count``) are part of
``FactorStudyRepository`` because the factor study fills the panel; the readers are here.
Postgres and in-memory twins implement the same behaviour.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class StrategyRunRecord(BaseModel):
    """One stored run, as the repository keeps it (JSON columns stay plain dicts)."""

    id: UUID
    user_id: UUID
    created_at: datetime
    status: str
    source: str
    goal: str = ""
    model: str | None = None
    attempts: int = 0
    proposal: dict[str, Any] | None = None
    errors: list[str] = Field(default_factory=list)
    spec: dict[str, Any] | None = None  # ``StrategySpec.canonical()``
    fingerprint: str | None = None
    panel_batch: UUID | None = None  # the batch the result was computed on
    result: dict[str, Any] | None = None
    verdict: dict[str, Any] | None = None
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    tried_before: int = 0
    requeues: int = 0


class StrategyLabRepository(Protocol):
    async def panel_days(self, batch: UUID) -> list[date]:
        """The trading dates stored for ``batch``, ascending."""
        ...

    async def load_panel_day(self, batch: UUID, day: date) -> bytes | None:
        """One stored snapshot (``strategy_panel`` bytes), or None when it is gone."""
        ...

    async def create_strategy_run(self, run: StrategyRunRecord) -> None: ...

    async def get_strategy_run(self, user_id: UUID, run_id: UUID) -> StrategyRunRecord | None:
        """The run when it belongs to ``user_id``, else None."""
        ...

    async def list_strategy_runs(
        self, user_id: UUID, *, limit: int, offset: int
    ) -> tuple[list[StrategyRunRecord], int]:
        """Newest first, with the user's total."""
        ...

    async def count_active_strategy_runs(self, user_id: UUID) -> int:
        """Queued plus running runs of the user."""
        ...

    async def count_strategy_runs_since(self, user_id: UUID, since: datetime) -> int:
        """Runs the user created at or after ``since`` (every status)."""
        ...

    async def count_distinct_fingerprints(self, user_id: UUID) -> int:
        """Distinct strategy fingerprints among the user's runs."""
        ...

    async def find_done_strategy_run(
        self, user_id: UUID, fingerprint: str, batch: UUID
    ) -> StrategyRunRecord | None:
        """The user's newest ``done`` run with this fingerprint computed on ``batch``."""
        ...

    async def find_active_strategy_run(
        self, user_id: UUID, fingerprint: str
    ) -> StrategyRunRecord | None:
        """The user's newest queued or running run with this fingerprint."""
        ...

    async def claim_strategy_run(self, now: datetime) -> StrategyRunRecord | None:
        """Oldest queued run -> running (``started_at = now``), skipping rows another worker
        holds; None when nothing is queued."""
        ...

    async def finish_strategy_run(
        self,
        run_id: UUID,
        *,
        now: datetime,
        panel_batch: UUID,
        result: dict[str, Any],
        verdict: dict[str, Any],
    ) -> None:
        """Mark a running run ``done`` with its result and verdict."""
        ...

    async def fail_strategy_run(self, run_id: UUID, *, now: datetime, error: str) -> None:
        """Mark a run ``failed`` with a plain message."""
        ...

    async def recover_stale_strategy_runs(
        self, *, started_before: datetime, now: datetime
    ) -> tuple[int, int]:
        """Runs ``running`` since before ``started_before``: the first time back to ``queued``,
        afterwards ``failed``. Returns ``(requeued, failed)``."""
        ...
