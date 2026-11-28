"""In-memory twin of ``db/international_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from datetime import datetime

from quant_signal.domain.international import InternationalPoint
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.international_models import InternationalDailyRow


class MemoryInternationalMixin:
    def _intl_store(self) -> dict[tuple[str, object], InternationalPoint]:
        if not hasattr(self, "_international"):
            self._international: dict[tuple[str, object], InternationalPoint] = {}
        return self._international

    async def upsert_international_points(self, rows: list[InternationalPoint]) -> int:
        store, written = self._intl_store(), 0
        for row in rows:
            key = (row.series, row.trade_date)
            if key not in store:  # published rows are final
                enforce_column_limits(InternationalDailyRow, row.model_dump())
                store[key] = row
                written += 1
        return written

    async def international_points(
        self, as_of: datetime, per_series: int = 21
    ) -> dict[str, list[InternationalPoint]]:
        grouped: dict[str, list[InternationalPoint]] = {}
        for row in self._intl_store().values():
            if row.available_at <= as_of:
                grouped.setdefault(row.series, []).append(row)
        return {
            series: sorted(rows, key=lambda r: r.trade_date)[-per_series:]
            for series, rows in grouped.items()
        }
