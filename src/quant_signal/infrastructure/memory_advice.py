"""In-memory twin of ``application/advice_ports.py`` (tests and demo mode).

Every method runs without awaiting inside its body, so on one event loop each is atomic,
matching the row locks the Postgres version takes.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from quant_signal.domain.advice import AdviceOutcome, AdviceRecord
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.advice_models import AdviceOutcomeRow, AdviceRow


def _awaiting_key(record: AdviceRecord) -> tuple[date, datetime, str]:
    """The keyset order of the awaiting queue. A UUID's lowercase hex string sorts like its
    bytes, which is how Postgres orders the ``uuid`` type."""
    return (record.as_of, record.created_at, str(record.id))


class MemoryAdviceMixin:
    """Advice records and outcomes held in dicts; there are no rows and no transactions."""

    @property
    def advice_records(self) -> dict[UUID, AdviceRecord]:
        store = self.__dict__.get("_advice_records")
        if store is None:
            store = self.__dict__["_advice_records"] = {}
        return store

    @property
    def advice_outcomes(self) -> dict[tuple[UUID, int], AdviceOutcome]:
        store = self.__dict__.get("_advice_outcomes")
        if store is None:
            store = self.__dict__["_advice_outcomes"] = {}
        return store

    async def save_advice(self, record: AdviceRecord) -> None:
        enforce_column_limits(AdviceRow, record.model_dump())
        if record.id in self.advice_records:
            raise ValueError(f"advice {record.id} already exists")
        self.advice_records[record.id] = record.model_copy(deep=True)

    async def get_advice(self, advice_id: UUID) -> AdviceRecord | None:
        record = self.advice_records.get(advice_id)
        return None if record is None else record.model_copy(deep=True)

    async def list_advice(
        self,
        *,
        kind: str | None = None,
        symbol: str | None = None,
        since: date | None = None,
        limit: int,
        offset: int = 0,
        owner_only_kinds: tuple[str, ...] = (),
        viewer_id: UUID | None = None,
    ) -> tuple[list[AdviceRecord], int]:
        wanted_symbol = symbol.upper() if symbol is not None else None
        found = [
            record
            for record in self.advice_records.values()
            if (kind is None or record.kind == kind)
            and (wanted_symbol is None or record.symbol.upper() == wanted_symbol)
            and (since is None or record.as_of >= since)
            # NULL never equals anything, as in SQL: an owner-only record with no user (or a
            # caller with no user) is visible to nobody.
            and (
                record.kind not in owner_only_kinds
                or (viewer_id is not None and record.user_id == viewer_id)
            )
        ]
        found.sort(key=lambda record: (record.created_at, str(record.id)), reverse=True)
        page = [self._list_copy(record) for record in found[offset : offset + limit]]
        return page, len(found)

    async def list_advice_awaiting_outcomes(
        self,
        *,
        horizons: tuple[int, ...],
        limit: int,
        after: tuple[date, datetime, UUID] | None = None,
        since: date | None = None,
    ) -> list[AdviceRecord]:
        cursor = None if after is None else (after[0], after[1], str(after[2]))
        found = []
        for record in self.advice_records.values():
            if since is not None and record.as_of < since:
                continue
            if cursor is not None and _awaiting_key(record) <= cursor:
                continue
            for horizon in horizons:
                outcome = self.advice_outcomes.get((record.id, horizon))
                if outcome is None or not outcome.final:
                    found.append(record)
                    break
        found.sort(key=_awaiting_key)
        return [self._list_copy(record) for record in found[:limit]]

    async def set_advice_reference_close(self, advice_id: UUID, close: float) -> None:
        record = self.advice_records.get(advice_id)
        if record is not None:
            record.reference_close = close

    async def upsert_advice_outcomes(self, outcomes: list[AdviceOutcome]) -> None:
        for outcome in outcomes:
            enforce_column_limits(AdviceOutcomeRow, outcome.model_dump())
            if outcome.advice_id not in self.advice_records:
                raise ValueError(f"no advice {outcome.advice_id}")
        for outcome in outcomes:
            key = (outcome.advice_id, outcome.horizon)
            stored = self.advice_outcomes.get(key)
            if stored is not None and stored.final and not outcome.final:
                continue
            self.advice_outcomes[key] = outcome.model_copy(deep=True)

    async def list_advice_outcomes(self, advice_ids: list[UUID]) -> list[AdviceOutcome]:
        wanted = set(advice_ids)
        found = [
            outcome
            for outcome in self.advice_outcomes.values()
            if outcome.advice_id in wanted
        ]
        found.sort(key=lambda outcome: (str(outcome.advice_id), outcome.horizon))
        return [outcome.model_copy(deep=True) for outcome in found]

    @staticmethod
    def _list_copy(record: AdviceRecord) -> AdviceRecord:
        """A copy for the list endpoints: no evidence, but the byte count is kept."""
        copy = record.model_copy(deep=True)
        copy.evidence = None
        return copy
