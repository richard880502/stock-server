"""Postgres storage for factor study reports, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_factor_study.MemoryFactorStudyMixin``. Helpers are prefixed ``_study_``.
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.factor_study import FactorStudyReport
from quant_signal.infrastructure.db.factor_study_models import FactorStudyReportRow


class FactorStudyRepositoryMixin:
    """Expects ``self.session``; every writer commits its own work."""

    session: AsyncSession

    async def save_factor_study(self, report: FactorStudyReport) -> None:
        try:
            if await self.session.get(FactorStudyReportRow, report.id) is not None:
                raise ValueError(f"factor study {report.id} already exists")
            self.session.add(
                FactorStudyReportRow(
                    id=report.id,
                    version=report.version,
                    as_of=report.as_of,
                    computed_at=report.computed_at,
                    payload=report.model_dump(mode="json"),
                )
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def latest_factor_study(self, version: str) -> FactorStudyReport | None:
        row = (
            await self.session.execute(
                select(FactorStudyReportRow)
                .where(FactorStudyReportRow.version == version)
                .order_by(
                    FactorStudyReportRow.as_of.desc(),
                    FactorStudyReportRow.computed_at.desc(),
                    FactorStudyReportRow.id.desc(),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return None if row is None else FactorStudyReport.model_validate(row.payload)

    async def prune_factor_studies(self, version: str, keep: int) -> int:
        newest = (
            select(FactorStudyReportRow.id)
            .where(FactorStudyReportRow.version == version)
            .order_by(
                FactorStudyReportRow.as_of.desc(),
                FactorStudyReportRow.computed_at.desc(),
                FactorStudyReportRow.id.desc(),
            )
            .limit(max(keep, 0))
        )
        result = await self.session.execute(
            delete(FactorStudyReportRow).where(FactorStudyReportRow.id.not_in(newest))
        )
        await self.session.commit()
        return result.rowcount or 0
