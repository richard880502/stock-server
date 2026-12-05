"""In-memory twin of ``db/regulator_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from quant_signal.domain.regulator import RegulatorNotice
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.regulator_models import RegulatorNoticeRow


class MemoryRegulatorMixin:
    def _rg_rows(self) -> dict[tuple[str, str, str], RegulatorNotice]:
        return self.__dict__.setdefault("_rg_notice_rows", {})

    async def upsert_regulator_notices(self, items: list[RegulatorNotice]) -> int:
        store, written = self._rg_rows(), 0
        for item in items:
            enforce_column_limits(RegulatorNoticeRow, item.model_dump())
            key = (item.source, item.kind, item.external_id)
            previous = store.get(key)
            if previous is None:
                store[key] = item.model_copy(deep=True)
                written += 1
        return written

    async def known_regulator_notices(
        self, items: list[RegulatorNotice]
    ) -> set[tuple[str, str, str]]:
        store = self._rg_rows()
        keys = {(i.source, i.kind, i.external_id) for i in items}
        return {key for key in keys if key in store}

    async def rematch_regulator_symbols(
        self, match: Callable[[RegulatorNotice], list[str]], at: datetime
    ) -> tuple[int, int]:
        examined = changed = 0
        for key, row in list(self._rg_rows().items()):
            if row.kind != "penalty":
                continue
            examined += 1
            symbols = match(row)
            if symbols != row.symbols:
                self._rg_rows()[key] = row.model_copy(
                    update={"symbols": list(symbols), "symbols_matched_at": at}
                )
                changed += 1
        return examined, changed

    @staticmethod
    def _rg_as_seen(row: RegulatorNotice, cutoff: datetime) -> RegulatorNotice:
        """A copy as of ``cutoff``: a link made after it does not exist yet."""
        copy = row.model_copy(deep=True)
        if row.symbols_matched_at and row.symbols_matched_at > cutoff:
            copy.symbols = []
        return copy

    def _rg_visible(
        self, as_of: date, cutoff: datetime, start: date | None, end: date | None
    ) -> list[RegulatorNotice]:
        last = min(end, as_of) if end is not None else as_of
        return [
            row
            for row in self._rg_rows().values()
            if row.published_on <= last
            and row.first_seen_at <= cutoff
            and (start is None or row.published_on >= start)
        ]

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
        rows = [
            row
            for row in self._rg_visible(as_of, cutoff, start, end)
            if (kind is None or row.kind == kind)
        ]
        rows = [self._rg_as_seen(row, cutoff) for row in rows]
        if symbols is not None:
            rows = [r for r in rows if any(s.upper() in r.symbols for s in symbols)]
        # plain code-point order on every key, as the database does with COLLATE "C"
        rows.sort(
            key=lambda r: (r.published_on, r.first_seen_at, r.kind, r.external_id), reverse=True
        )
        return rows[offset : offset + limit], len(rows)

    async def regulator_daily_counts(
        self,
        *,
        as_of: date,
        cutoff: datetime,
        start: date,
        end: date,
        kind: str | None = None,
    ) -> list[tuple[date, str, int]]:
        tally: dict[tuple[date, str], int] = {}
        for row in self._rg_visible(as_of, cutoff, start, end):
            if kind is None or row.kind == kind:
                key = (row.published_on, row.kind)
                tally[key] = tally.get(key, 0) + 1
        return sorted((day, name, count) for (day, name), count in tally.items())

    async def regulator_extent(self, cutoff: datetime) -> tuple[datetime | None, datetime | None]:
        moments = [r.first_seen_at for r in self._rg_rows().values() if r.first_seen_at <= cutoff]
        return (min(moments), max(moments)) if moments else (None, None)
