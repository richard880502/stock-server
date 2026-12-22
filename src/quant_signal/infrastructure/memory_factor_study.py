"""In-memory twin of ``application/factor_study_ports.py`` (tests and demo mode).

Every method runs without awaiting inside its body, so on one event loop each is atomic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from uuid import UUID

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.factor_study_ports import InputStats
from quant_signal.domain.factor_study import FactorStudyReport
from quant_signal.infrastructure.db.factor_study_models import FactorStudyReportRow


def _newest_first(report: FactorStudyReport) -> tuple:
    """Postgres orders by ``as_of``, ``computed_at``, then ``id`` (a UUID's hex sorts like it)."""
    return (report.as_of, report.computed_at, str(report.id))


class MemoryFactorStudyMixin:
    """Reports held in a dict; there are no rows and no transactions."""

    @property
    def factor_studies(self) -> dict[UUID, FactorStudyReport]:
        store = self.__dict__.get("_factor_studies")
        if store is None:
            store = self.__dict__["_factor_studies"] = {}
        return store

    async def save_factor_study(self, report: FactorStudyReport) -> None:
        if len(report.version) > FactorStudyReportRow.version.type.length:
            raise ValueError(f"factor study version too long: {report.version!r}")
        if report.id in self.factor_studies:
            raise ValueError(f"factor study {report.id} already exists")
        # Round-trip through JSON so a report that Postgres would store differently
        # (dates as text, tuples as lists) reads back the same here.
        self.factor_studies[report.id] = FactorStudyReport.model_validate(
            report.model_dump(mode="json")
        )

    async def latest_factor_study(self, version: str) -> FactorStudyReport | None:
        found = [r for r in self.factor_studies.values() if r.version == version]
        if not found:
            return None
        return max(found, key=_newest_first).model_copy(deep=True)

    async def prune_factor_studies(self, version: str, keep: int) -> int:
        same = sorted(
            (r for r in self.factor_studies.values() if r.version == version),
            key=_newest_first,
            reverse=True,
        )
        survivors = {r.id for r in same[: max(keep, 0)]}
        doomed = [report_id for report_id in self.factor_studies if report_id not in survivors]
        for report_id in doomed:
            del self.factor_studies[report_id]
        return len(doomed)

    @asynccontextmanager
    async def study_lock(self) -> AsyncIterator[bool]:
        if self.__dict__.get("_study_running"):
            yield False
            return
        self.__dict__["_study_running"] = True
        try:
            yield True
        finally:
            self.__dict__["_study_running"] = False

    async def study_input_stats(self) -> InputStats:
        margin: dict[tuple[str, date], set[str]] = {}
        for row in getattr(self, "market_stock_days", {}).values():
            if row.margin_balance is not None:
                margin.setdefault((row.market, row.trading_date), set()).add(row.symbol)
        short = getattr(self, "sd_store", {})
        sources = {
            "risk_flags": getattr(self, "risk_flags", []),
            "insider": short.get("insider", []),
            "dividends": short.get("dividend", []),
            "revenue": getattr(self, "revenue_rows", []),
            "financials": getattr(self, "financial_rows", []),
        }
        published: dict[str, dict[date, int]] = {}
        for name, rows in sources.items():
            counts = published.setdefault(name, {})
            for row in rows:
                day = row.available_at.astimezone(TAIPEI).date()
                counts[day] = counts.get(day, 0) + 1
        return InputStats(
            margin={key: len(symbols) for key, symbols in margin.items()}, published=published
        )
