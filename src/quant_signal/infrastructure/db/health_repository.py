"""Postgres queries of the data-health report, mixed into ``PostgresQuantRepository``.

Every table is read with ONE grouped query for the whole window (never per day or per
symbol). Helpers are prefixed ``_health_``.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Date,
    DateTime,
    Integer,
    cast,
    func,
    literal,
    select,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from quant_signal.application.data_health_ports import (
    DailySeries,
    FeedFact,
    Measure,
    PttDay,
    SourceFacts,
)
from quant_signal.infrastructure.db.models import (
    Base,
    FetchCoverageRow,
    SyncJobRow,
    UsageCounterRow,
)
from quant_signal.infrastructure.db.news_media_models import NewsFeedStateRow
from quant_signal.infrastructure.db.social_models import SocialRunRow, SocialStateRow

TAIPEI = ZoneInfo("Asia/Taipei")
PTT_SOURCE = "ptt_stock"
MARKET_STOCK_DAY = "market_stock_day"
# What a closed day looks like in ``fetch_coverage`` (source, dataset): both exchanges' price
# fetch and the futures exchange's institutional fetch each recorded ``empty`` for it.
CLOSURE_EVIDENCE = (
    ("twse_official", MARKET_STOCK_DAY),
    ("tpex_official", MARKET_STOCK_DAY),
    ("taifex_derivatives", "futures_institutional"),
)


def _health_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, TAIPEI).astimezone(UTC)


def _health_day(column: ColumnElement) -> ColumnElement:
    """A timestamptz column as its Taipei calendar day."""
    return cast(func.timezone("Asia/Taipei", column), Date)


def _health_taipei_day(moment: datetime | None) -> date | None:
    return None if moment is None else moment.astimezone(TAIPEI).date()


def _health_filters(table, measure: Measure) -> list[ColumnElement]:
    filters: list[ColumnElement] = [table.c[name] == value for name, value in measure.where]
    if measure.nonzero is not None:
        filters.append(table.c[measure.nonzero] != 0)
    return filters


def _health_count(table, measure: Measure) -> ColumnElement:
    if measure.distinct is not None:
        return func.count(func.distinct(table.c[measure.distinct]))
    return func.count()


class HealthRepositoryMixin:
    """Expects ``self.session``; read-only."""

    session: AsyncSession

    async def health_daily_counts(
        self, measures: Mapping[str, Measure], start: date, end: date
    ) -> dict[str, DailySeries]:
        out: dict[str, DailySeries] = {}
        coverage = {key: m for key, m in measures.items() if m.kind == "coverage"}
        for key, measure in measures.items():
            if measure.kind == "day":
                out[key] = await self._health_table_series(measure, start, end)
        if coverage:
            out.update(await self._health_coverage_series(coverage, start, end))
        return out

    async def _health_table_series(self, measure: Measure, start: date, end: date) -> DailySeries:
        table = Base.metadata.tables[measure.table or ""]
        column = table.c[measure.column or ""]
        filters = _health_filters(table, measure)
        if measure.timestamp:
            day = _health_day(column)
            bounds = [
                column >= _health_midnight(start),
                column < _health_midnight(end + timedelta(days=1)),
            ]
        else:
            day = column
            bounds = [column >= start, column <= end]
        statement = (
            select(day.label("day"), _health_count(table, measure).label("n"))
            .where(*bounds, *filters)
            .group_by(day)
        )
        rows = (await self.session.execute(statement)).all()
        series = DailySeries(counts={row.day: int(row.n) for row in rows})
        if not series.counts:
            # Nothing in the window: is the table empty, or did it stop long ago? Plain min /
            # max of the raw column (no cast inside the aggregate); a timestamp is turned into
            # its Taipei day here.
            edges = (
                await self.session.execute(
                    select(func.min(column), func.max(column)).where(*filters)
                )
            ).one()
            series.earliest_any, series.latest_any = (
                (_health_taipei_day(edge) for edge in edges)
                if measure.timestamp
                else (edges[0], edges[1])
            )
        return series

    async def _health_coverage_series(
        self, measures: Mapping[str, Measure], start: date, end: date
    ) -> dict[str, DailySeries]:
        pairs = {m.coverage: key for key, m in measures.items() if m.coverage is not None}
        statuses = sorted({status for m in measures.values() for status in m.statuses})
        # Source and dataset first, so the primary key (source, dataset, ...) is used.
        known = (
            FetchCoverageRow.source.in_(sorted({source for source, _ in pairs})),
            FetchCoverageRow.dataset.in_(sorted({dataset for _, dataset in pairs})),
            tuple_(FetchCoverageRow.source, FetchCoverageRow.dataset).in_(list(pairs)),
        )
        day = _health_day(FetchCoverageRow.fetched_at)
        statement = (
            select(
                FetchCoverageRow.source,
                FetchCoverageRow.dataset,
                day.label("day"),
                FetchCoverageRow.status,
                func.count().label("n"),
            )
            .where(
                *known,
                FetchCoverageRow.status.in_(statuses),
                FetchCoverageRow.fetched_at >= _health_midnight(start),
                FetchCoverageRow.fetched_at < _health_midnight(end + timedelta(days=1)),
            )
            .group_by(
                FetchCoverageRow.source, FetchCoverageRow.dataset, FetchCoverageRow.status, day
            )
        )
        out = {key: DailySeries() for key in pairs.values()}
        for row in (await self.session.execute(statement)).all():
            key = pairs[(row.source, row.dataset)]
            if row.status in measures[key].statuses:
                out[key].counts[row.day] = out[key].counts.get(row.day, 0) + int(row.n)
        empty = [pair for pair, key in pairs.items() if not out[key].counts]
        if empty:
            edges = await self.session.execute(
                select(
                    FetchCoverageRow.source,
                    FetchCoverageRow.dataset,
                    FetchCoverageRow.status,
                    func.min(FetchCoverageRow.fetched_at),
                    func.max(FetchCoverageRow.fetched_at),
                )
                .where(
                    FetchCoverageRow.source.in_(sorted({source for source, _ in empty})),
                    FetchCoverageRow.dataset.in_(sorted({dataset for _, dataset in empty})),
                    tuple_(FetchCoverageRow.source, FetchCoverageRow.dataset).in_(empty),
                    FetchCoverageRow.status.in_(statuses),
                )
                .group_by(
                    FetchCoverageRow.source, FetchCoverageRow.dataset, FetchCoverageRow.status
                )
            )
            for source, dataset, status, first, last in edges.all():
                key = pairs[(source, dataset)]
                if status not in measures[key].statuses:
                    continue
                series = out[key]
                low, high = _health_taipei_day(first), _health_taipei_day(last)
                series.earliest_any = (
                    low if series.earliest_any is None else min(series.earliest_any, low)
                )
                series.latest_any = (
                    high if series.latest_any is None else max(series.latest_any, high)
                )
        return out

    async def health_period_counts(
        self, measures: Mapping[str, Measure], since: date
    ) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for key, measure in measures.items():
            table = Base.metadata.tables[measure.table or ""]
            columns = [table.c[name] for name in measure.period_columns]
            lead = columns[0]
            # Only the recent periods: the first period column is a "YYYY-MM" label or a year.
            floor = since.year if isinstance(lead.type, Integer) else f"{since:%Y-%m}"
            statement = (
                select(*columns, _health_count(table, measure).label("n"))
                .where(lead >= floor, *_health_filters(table, measure))
                .group_by(*columns)
            )
            counts: dict[str, int] = {}
            for row in (await self.session.execute(statement)).all():
                parts = row[:-1]
                label = str(parts[0]) if len(parts) == 1 else f"{parts[0]}Q{parts[1]}"
                counts[label] = int(row[-1])
            out[key] = counts
        return out

    async def health_closed_days(self, start: date, end: date) -> set[date]:
        """Days with POSITIVE evidence of a closure the trading calendar does not know (typhoon
        day): both exchanges' whole-market price fetch and the futures exchange's fetch each
        recorded ``empty`` for the day, after the day was over. A day with no ``ok`` record
        alone is not evidence (the collector may simply not have run)."""
        rows = FetchCoverageRow
        period_day = cast(rows.period, Date)
        statement = (
            select(rows.period)
            .where(
                rows.source.in_([source for source, _ in CLOSURE_EVIDENCE]),
                rows.dataset.in_(sorted({dataset for _, dataset in CLOSURE_EVIDENCE})),
                tuple_(rows.source, rows.dataset).in_(list(CLOSURE_EVIDENCE)),
                rows.status == "empty",
                rows.period.op("~")(literal(r"^\d{4}-\d{2}-\d{2}$")),
                rows.period >= start.isoformat(),
                rows.period <= end.isoformat(),
                rows.fetched_at >= func.timezone("Asia/Taipei", cast(period_day + 1, DateTime)),
            )
            .group_by(rows.period)
            .having(func.count(func.distinct(rows.source)) >= len(CLOSURE_EVIDENCE))
        )
        return {date.fromisoformat(row.period) for row in (await self.session.execute(statement))}

    async def health_source_facts(
        self, start: date, end: date, today: date, sources: Collection[str]
    ) -> SourceFacts:
        facts = SourceFacts()
        since = _health_midnight(start)
        until = _health_midnight(end + timedelta(days=1))

        fetched_day = _health_day(FetchCoverageRow.fetched_at)
        coverage = await self.session.execute(
            select(
                FetchCoverageRow.source,
                fetched_day.label("day"),
                FetchCoverageRow.status,
                func.count().label("n"),
            )
            .where(
                FetchCoverageRow.source.in_(sorted(sources)),
                FetchCoverageRow.fetched_at >= since,
                FetchCoverageRow.fetched_at < until,
            )
            .group_by(FetchCoverageRow.source, fetched_day, FetchCoverageRow.status)
        )
        for row in coverage.all():
            ok, empty = facts.coverage.setdefault(row.source, {}).get(row.day, (0, 0))
            facts.coverage[row.source][row.day] = (
                (ok + row.n, empty) if row.status == "ok" else (ok, empty + row.n)
            )

        job_moment = func.coalesce(SyncJobRow.completed_at, SyncJobRow.created_at)
        job_day = _health_day(job_moment)
        jobs = await self.session.execute(
            select(job_day.label("day"), SyncJobRow.status, func.count().label("n"))
            .where(
                SyncJobRow.status.in_(("completed", "failed")),
                job_moment >= since,
                job_moment < until,
            )
            .group_by(job_day, SyncJobRow.status)
        )
        for row in jobs.all():
            done, failed = facts.sync_jobs.get(row.day, (0, 0))
            facts.sync_jobs[row.day] = (
                (done + row.n, failed) if row.status == "completed" else (done, failed + row.n)
            )

        run_day = _health_day(SocialRunRow.started_at)
        runs = await self.session.execute(
            select(
                run_day.label("day"),
                func.count().label("runs"),
                func.coalesce(func.sum(SocialRunRow.requests), 0).label("requests"),
                func.count().filter(SocialRunRow.blocked).label("blocked"),
                func.count().filter(~SocialRunRow.ok, ~SocialRunRow.blocked).label("failed"),
            )
            .where(
                SocialRunRow.source == PTT_SOURCE,
                SocialRunRow.started_at >= since,
                SocialRunRow.started_at < until,
            )
            .group_by(run_day)
        )
        for row in runs.all():
            facts.ptt[row.day] = PttDay(
                runs=int(row.runs),
                requests=int(row.requests),
                blocked=int(row.blocked),
                failed=int(row.failed),
            )
        facts.ptt_blocked_until = await self.session.scalar(
            select(SocialStateRow.blocked_until).where(SocialStateRow.source == PTT_SOURCE)
        )

        feeds = await self.session.execute(select(NewsFeedStateRow).order_by(NewsFeedStateRow.url))
        facts.feeds = [
            FeedFact(
                source=feed.source,
                url=feed.url,
                last_status=feed.last_status,
                last_http=feed.last_http,
                requests_day=feed.requests_day,
                requests_count=feed.requests_count,
                blocked_until=feed.blocked_until,
                error_streak=feed.error_streak,
                last_ok_at=feed.last_ok_at,
            )
            for feed in feeds.scalars()
        ]

        usage = await self.session.execute(
            select(UsageCounterRow.day, func.sum(UsageCounterRow.count))
            .where(
                UsageCounterRow.action == "llm",
                UsageCounterRow.day >= start,
                UsageCounterRow.day <= end,
            )
            .group_by(UsageCounterRow.day)
        )
        facts.llm_requests = {day: int(total) for day, total in usage.all()}
        return facts
