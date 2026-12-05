"""In-memory twin of ``application/factor_study_ports.py`` (tests and demo mode).

Every method runs without awaiting inside its body, so on one event loop each is atomic.
"""

from __future__ import annotations

from uuid import UUID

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
