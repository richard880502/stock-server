"""Postgres storage for factor study reports, mixed into ``PostgresQuantRepository``.

Behaves like ``memory_factor_study.MemoryFactorStudyMixin``. Helpers are prefixed ``_study_``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.factor_study_ports import InputStats
from quant_signal.domain.factor_study import FactorStudyReport
from quant_signal.infrastructure.db.factor_study_models import FactorStudyReportRow

_LOCK_KEY = "factor-study-run"
# input name (``factor_study_inputs.INPUT_LOOKBACK_DAYS``) -> append-only table
_APPENDED = {
    "risk_flags": "market_risk_flags",
    "insider": "insider_holdings_monthly",
    "dividends": "dividend_events",
    "revenue": "monthly_revenue",
    "financials": "quarterly_financials",
}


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

    @asynccontextmanager
    async def study_lock(self) -> AsyncIterator[bool]:
        """A session-level advisory lock on a connection of its own: the run's session gives
        its connection back between dates. Autocommit, so it keeps no transaction open."""
        async with self.session.bind.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            held = await connection.scalar(
                text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": _LOCK_KEY}
            )
            try:
                yield bool(held)
            finally:
                await connection.invalidate()  # closing the connection releases the lock

    async def study_input_stats(self) -> InputStats:
        margin = await self.session.execute(
            text(
                "SELECT market, trading_date, count(DISTINCT symbol) FROM market_stock_daily "
                "WHERE margin_balance IS NOT NULL GROUP BY market, trading_date"
            )
        )
        published: dict[str, dict[date, int]] = {}
        for name, table in _APPENDED.items():
            rows = await self.session.execute(
                text(
                    "SELECT CAST(timezone('Asia/Taipei', available_at) AS date), count(*) "
                    f"FROM {table} GROUP BY 1"  # noqa: S608 - fixed table names
                )
            )
            published[name] = dict(rows.tuples().all())
        return InputStats(
            margin={(market, day): count for market, day, count in margin.all()},
            published=published,
        )
