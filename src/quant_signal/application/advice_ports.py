"""Storage contract for AI advice records and outcomes (Postgres and in-memory twins)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from quant_signal.domain.advice import AdviceOutcome, AdviceRecord


class AdviceRepository(Protocol):
    async def save_advice(self, record: AdviceRecord) -> None:
        """Insert one record. Records are never updated, except ``reference_close``."""
        ...

    async def get_advice(self, advice_id: UUID) -> AdviceRecord | None:
        """One record with its evidence."""
        ...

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
        """Newest first (``created_at`` then ``id``, both descending), with the total before
        paging. ``since`` filters on ``as_of >= since``. A record whose kind is in
        ``owner_only_kinds`` is returned only when its ``user_id`` equals ``viewer_id`` (never
        when either is ``None``); ``total`` counts the same rows. ``evidence`` is ``None`` on
        every record returned here (``evidence_bytes`` is kept)."""
        ...

    async def list_advice_awaiting_outcomes(
        self,
        *,
        horizons: tuple[int, ...],
        limit: int,
        after: tuple[date, datetime, UUID] | None = None,
        since: date | None = None,
    ) -> list[AdviceRecord]:
        """Records that lack a ``final`` outcome for at least one of ``horizons``, ordered by
        ``(as_of, created_at, id)`` ascending, without evidence. ``after`` is a keyset cursor:
        only rows strictly after that ``(as_of, created_at, id)``. ``since`` filters on
        ``as_of >= since``."""
        ...

    async def set_advice_reference_close(self, advice_id: UUID, close: float) -> None: ...

    async def upsert_advice_outcomes(self, outcomes: list[AdviceOutcome]) -> None:
        """One row per (advice_id, horizon). A stored ``final`` row is never replaced by a
        row that is not final."""
        ...

    async def list_advice_outcomes(self, advice_ids: list[UUID]) -> list[AdviceOutcome]:
        """Outcomes of the given records, ordered by (advice_id, horizon)."""
        ...
