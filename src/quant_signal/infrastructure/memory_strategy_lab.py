"""In-memory twin of ``db/strategy_lab_repository.py`` (tests and demo mode).

Every method runs without awaiting inside its body, so on one event loop each is atomic.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from quant_signal.application.factor_study_ports import StoredSnapshot
from quant_signal.application.strategy_lab_ports import StrategyRunRecord
from quant_signal.infrastructure.db.strategy_lab_repository import STALE_RUN_ERROR


class MemoryStrategyLabMixin:
    @property
    def panel_store(self) -> dict[tuple[UUID, date], tuple[str, int, bytes, datetime]]:
        return self.__dict__.setdefault("_panel_store", {})

    @property
    def panel_marks(self) -> dict[tuple[UUID, date], tuple[str | None, str | None]]:
        """``(definition, inputs)`` per stored snapshot."""
        return self.__dict__.setdefault("_panel_marks", {})

    @property
    def strategy_runs(self) -> dict[UUID, StrategyRunRecord]:
        return self.__dict__.setdefault("_strategy_runs", {})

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
        self.panel_store[(batch, day)] = (version, rows, bytes(payload), now)
        self.panel_marks[(batch, day)] = (definition, inputs)

    async def stored_snapshots(self, definition: str) -> dict[date, StoredSnapshot]:
        found = [
            (self.panel_store[key][3], str(key[0]), key, mark[1])
            for key, mark in self.panel_marks.items()
            if mark[0] == definition and key in self.panel_store
        ]
        # oldest first, so the newest of a date is the one left in the dict (Postgres takes
        # the smallest batch id among equals)
        found.sort(key=lambda item: item[1], reverse=True)
        found.sort(key=lambda item: item[0])
        return {
            key[1]: StoredSnapshot(key[0], inputs or "", computed_at)
            for computed_at, _, key, inputs in found
        }

    async def copy_panel_days(self, batch: UUID, sources: dict[date, UUID]) -> None:
        for day, source in sources.items():
            if (batch, day) not in self.panel_store:
                self.panel_store[(batch, day)] = self.panel_store[(source, day)]
                self.panel_marks[(batch, day)] = self.panel_marks[(source, day)]

    async def panel_day_count(self, batch: UUID) -> int:
        return sum(1 for key in self.panel_store if key[0] == batch)

    async def panel_days(self, batch: UUID) -> list[date]:
        return sorted(day for (stored, day) in self.panel_store if stored == batch)

    async def load_panel_day(self, batch: UUID, day: date) -> bytes | None:
        found = self.panel_store.get((batch, day))
        return None if found is None else found[2]

    async def prune_panel(self, keep_batch: UUID) -> int:
        doomed = [key for key in self.panel_store if key[0] != keep_batch]
        for key in doomed:
            del self.panel_store[key]
        return len(doomed)

    # ------------------------------------------------------------------ the runs

    async def create_strategy_run(self, run: StrategyRunRecord) -> None:
        if run.id in self.strategy_runs:
            raise ValueError(f"strategy run {run.id} already exists")
        self.strategy_runs[run.id] = run.model_copy(deep=True)

    async def get_strategy_run(self, user_id: UUID, run_id: UUID) -> StrategyRunRecord | None:
        run = self.strategy_runs.get(run_id)
        if run is None or run.user_id != user_id:
            return None
        return run.model_copy(deep=True)

    def _sl_mine(self, user_id: UUID) -> list[StrategyRunRecord]:
        return [run for run in self.strategy_runs.values() if run.user_id == user_id]

    async def list_strategy_runs(
        self, user_id: UUID, *, limit: int, offset: int
    ) -> tuple[list[StrategyRunRecord], int]:
        mine = sorted(self._sl_mine(user_id), key=lambda r: (r.created_at, str(r.id)), reverse=True)
        return [run.model_copy(deep=True) for run in mine[offset : offset + limit]], len(mine)

    async def count_active_strategy_runs(self, user_id: UUID) -> int:
        return sum(1 for run in self._sl_mine(user_id) if run.status in ("queued", "running"))

    async def count_strategy_runs_since(self, user_id: UUID, since: datetime) -> int:
        return sum(1 for run in self._sl_mine(user_id) if run.created_at >= since)

    async def count_distinct_fingerprints(self, user_id: UUID) -> int:
        return len({run.fingerprint for run in self._sl_mine(user_id) if run.fingerprint})

    async def find_done_strategy_run(
        self, user_id: UUID, fingerprint: str, batch: UUID
    ) -> StrategyRunRecord | None:
        found = [
            run
            for run in self._sl_mine(user_id)
            if run.status == "done" and run.fingerprint == fingerprint and run.panel_batch == batch
        ]
        if not found:
            return None
        return max(found, key=lambda r: (r.created_at, str(r.id))).model_copy(deep=True)

    async def find_active_strategy_run(
        self, user_id: UUID, fingerprint: str
    ) -> StrategyRunRecord | None:
        found = [
            run
            for run in self._sl_mine(user_id)
            if run.status in ("queued", "running") and run.fingerprint == fingerprint
        ]
        if not found:
            return None
        return max(found, key=lambda r: (r.created_at, str(r.id))).model_copy(deep=True)

    async def claim_strategy_run(self, now: datetime) -> StrategyRunRecord | None:
        queued = [run for run in self.strategy_runs.values() if run.status == "queued"]
        if not queued:
            return None
        run = min(queued, key=lambda r: (r.created_at, str(r.id)))
        run.status, run.started_at = "running", now
        return run.model_copy(deep=True)

    async def finish_strategy_run(
        self,
        run_id: UUID,
        *,
        now: datetime,
        panel_batch: UUID,
        result: dict[str, Any],
        verdict: dict[str, Any],
    ) -> None:
        run = self.strategy_runs[run_id]
        run.status, run.panel_batch, run.finished_at, run.error = "done", panel_batch, now, None
        run.result, run.verdict = dict(result), dict(verdict)

    async def fail_strategy_run(self, run_id: UUID, *, now: datetime, error: str) -> None:
        run = self.strategy_runs[run_id]
        run.status, run.error, run.finished_at = "failed", error[:500], now

    async def recover_stale_strategy_runs(
        self, *, started_before: datetime, now: datetime
    ) -> tuple[int, int]:
        requeued = failed = 0
        for run in self.strategy_runs.values():
            if (
                run.status != "running"
                or run.started_at is None
                or run.started_at >= started_before
            ):
                continue
            if run.requeues == 0:
                run.status, run.started_at, run.requeues = "queued", None, 1
                requeued += 1
            else:
                run.status, run.error, run.finished_at = "failed", STALE_RUN_ERROR, now
                failed += 1
        return requeued, failed
