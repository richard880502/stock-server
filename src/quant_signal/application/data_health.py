"""The data-health report: per dataset per day, what arrived, what is late, what is missing.

Reads only through ``HealthRepository`` (one grouped query per table for the whole window) and
judges with the pure rules of ``domain/data_health.py`` against the catalogue
(``data_health_catalogue.py``) and the Taiwan trading calendar. Nothing here calls a data vendor.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from quant_signal.application.data_health_catalogue import (
    DATASETS,
    PERIODIC,
    DatasetSpec,
)
from quant_signal.application.data_health_ports import (
    DailySeries,
    HealthRepository,
    PttDay,
    SourceFacts,
)
from quant_signal.application.data_health_schedule import (
    daily_due,
    period_due,
    period_due_date,
    sessions_after,
    weekly_due,
)
from quant_signal.application.data_sync import TAIPEI
from quant_signal.domain.data_health import (
    LEVEL_LABELS,
    PARTIAL_ALERT_RUN,
    CellStatus,
    DatasetHealth,
    DayCell,
    HealthReport,
    Level,
    Problem,
    SourceDay,
    SourceHealth,
    classify_cell,
    dataset_level,
    missing_run,
    partial_run,
    recent_normal,
    run_start,
    worst,
)
from quant_signal.quant.paper_calendar import is_trading_day

DEFAULT_DAYS = 30
MAX_DAYS = 90
# Earlier days fetched only to know the recent normal and to count a gap that began before
# the window.
LOOKBACK_DAYS = 45
# Rows dated beyond today exist (the night session is booked under the next trading day).
LOOKAHEAD_DAYS = 7

SOURCE_NAMES = {
    "twse_official": "證交所（TWSE）",
    "tpex_official": "櫃買中心（TPEx）",
    "taifex_derivatives": "期交所（TAIFEX）衍生品",
    "international": "國際連動（期交所夜盤、Cboe、FRED）",
    "fundamentals_data": "財報、營收與估值（公開資訊觀測站、交易所）",
    "holders_data": "集保與外資持股",
    "short_data": "借券、當沖、股利、董監事持股",
    "official_events": "重大訊息與風險註記",
    "news_sync": "個股新聞搜尋",
    "industry_classification": "產業分類",
}
# Stored feed source -> (opaque key, name) of the feeds the app knows by name. Any other feed
# (an operator's own RSS address) is folded into one generic entry: the page never shows a
# host name or the stored source string of a feed.
FEEDS = {
    "rss:cna.com.tw": ("news:cna", "中央社 RSS"),
    "rss:news.ltn.com.tw": ("news:ltn", "自由時報 RSS"),
    "rss:tw.yahoo.com": ("news:yahoo", "Yahoo 奇摩新聞 RSS"),
    "google_news_rss": ("news:google", "Google 新聞搜尋 RSS"),
}
OTHER_FEED = ("news:other", "其他新聞來源")
# The regulator's own feeds keep their state in the same table under ``fsc:<kind>``; they
# have a request budget of their own and are not news.
REGULATOR_FEED_PREFIX = "fsc:"
REGULATOR_FEED = ("regulator:fsc", "金管會公告 RSS")
OTHER_COVERAGE = ("coverage:other", "其他來源")
_NO_RUNS = PttDay()
# Coverage sources that are internal bookkeeping, not an outside party.
INTERNAL_COVERAGE = frozenset({"scheduler", "screener_snapshot"})
# Every ``fetch_coverage`` source the report knows how to name; the queries read only these.
KNOWN_COVERAGE_SOURCES = frozenset(SOURCE_NAMES) | INTERNAL_COVERAGE
# Years of monthly / quarterly periods the period counts look back.
PERIOD_LOOKBACK_DAYS = 3 * 366


@dataclass(frozen=True)
class SourceCaps:
    """The configured request limits the report compares usage with."""

    ptt_daily: int = 120
    news_feeds_daily: int = 240
    regulator_daily: int = 24
    llm_per_user_daily: int = 20
    shioaji_kbars_session: int = 150
    shioaji_ticks_session: int = 8


def _scan(start: date, end: date):
    cursor = start
    while cursor <= end:
        yield cursor
        cursor += timedelta(days=1)


def _due_for(spec: DatasetSpec, day: date, closed: frozenset[date]) -> datetime | None:
    if spec.schedule.calendar == "weekly":
        return weekly_due(day, closed)
    return daily_due(spec.schedule, day, closed)


def taipei_day(moment: datetime) -> date:
    return moment.astimezone(TAIPEI).date()


@dataclass
class _Judged:
    """The cells of one dataset over the whole fetched range, plus what is known about it."""

    days: list[date]
    statuses: list[CellStatus]
    counts: list[int]
    latest_date: date | None
    latest_count: int | None
    normal: float | None
    has_data: bool
    note: str | None = None
    # Periodic datasets: periods behind (None: computed from the days) and the newest label.
    lag: int | None = None
    latest_period: str | None = None


class DataHealthService:
    def __init__(
        self,
        repository: HealthRepository,
        caps: SourceCaps | None = None,
        disabled: frozenset[str] = frozenset(),
    ) -> None:
        self.repository = repository
        self.caps = caps or SourceCaps()
        # Keys of the datasets whose collector is switched off (``disabled_keys(settings)``).
        self.disabled = disabled

    # --- public ---------------------------------------------------------------------------------

    async def report(
        self,
        *,
        now: datetime,
        days: int = DEFAULT_DAYS,
        shioaji_usage: Mapping[str, Mapping[date, int]] | None = None,
    ) -> HealthReport:
        days = max(1, min(days, MAX_DAYS))
        today = taipei_day(now)
        window = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
        fetch_start = window[0] - timedelta(days=LOOKBACK_DAYS)
        fetch_end = today + timedelta(days=LOOKAHEAD_DAYS)

        closed = frozenset(await self.repository.health_closed_days(fetch_start, today))
        active = [spec for spec in DATASETS if spec.key not in self.disabled]
        day_measures = {s.key: s.measure for s in active if s.measure.kind != "period"}
        period_measures = {s.key: s.measure for s in active if s.measure.kind == "period"}
        series = await self.repository.health_daily_counts(day_measures, fetch_start, fetch_end)
        periods = await self.repository.health_period_counts(
            period_measures, today - timedelta(days=PERIOD_LOOKBACK_DAYS)
        )
        source_facts = await self.repository.health_source_facts(
            window[0], today, today, KNOWN_COVERAGE_SOURCES
        )

        datasets: list[DatasetHealth] = []
        problems: list[Problem] = []
        for spec in DATASETS:
            if spec.key in self.disabled:
                datasets.append(_disabled_health(spec, window))
                continue
            if spec.measure.kind == "period":
                judged = self._judge_periods(spec, periods.get(spec.key, {}), now, today)
            else:
                leader = series.get(spec.follows) if spec.follows else None
                judged = self._judge_days(
                    spec,
                    series.get(spec.key, DailySeries()),
                    now,
                    today,
                    fetch_start,
                    closed,
                    leader.counts if leader is not None else None,
                )
            health, found = self._summarise(spec, judged, window, now, today, closed)
            datasets.append(health)
            problems.extend(found)

        sources = self._sources(source_facts, window, today, now, shioaji_usage)
        problems.extend(self._source_problems(sources, now))
        problems.sort(key=lambda p: (p.level != "alert", -p.missed, p.name))
        overall = worst([p.level for p in problems])
        return HealthReport(
            as_of=now,
            days=window,
            overall=overall,
            overall_label=LEVEL_LABELS[overall],
            summary=_summary(overall, problems),
            problems=problems,
            datasets=datasets,
            sources=sources,
            inferred_closures=sorted(day for day in closed if window[0] <= day <= today),
        )

    # --- judging --------------------------------------------------------------------------------

    def _judge_days(
        self,
        spec: DatasetSpec,
        series: DailySeries,
        now: datetime,
        today: date,
        fetch_start: date,
        closed: frozenset[date],
        leader: Mapping[date, int] | None = None,
    ) -> _Judged:
        counts = series.counts
        # Datasets still being stored all day long (articles by timestamp) are small until the
        # day is over: judge their partial days only afterwards.
        accrues = spec.measure.timestamp and spec.cadence == "every_day"
        stored = sorted(day for day, count in counts.items() if count > 0)
        first = stored[0] if stored else series.earliest_any
        latest_date = stored[-1] if stored else series.latest_any
        history: dict[bool, list[int]] = {}
        days: list[date] = []
        statuses: list[CellStatus] = []
        shown: list[int] = []
        for day in _scan(fetch_start, today):
            due = _due_for(spec, day, closed)
            if first is None or day < first:
                due = None  # collection had not begun: nothing was expected yet
            count = counts.get(day, 0)
            if leader is not None and count == 0 and leader.get(day, 0) > 0:
                # The file that carries this series arrived without a row for it: the product
                # did not trade that night (thin futures), nothing is missing.
                due = None
            # Holidays carry fewer articles and posts: compare like with like.
            kind = is_trading_day(day) if spec.cadence == "every_day" else True
            normal = recent_normal(history.get(kind, []))
            status = classify_cell(
                count=count,
                due=due,
                now=now,
                today=today,
                normal=normal,
                due_day=None if due is None else taipei_day(due),
                check_partial=spec.check_partial,
                day_over=not accrues or day < today,
            )
            # Only complete days make up the normal: a lasting drop must not become it.
            if status == "complete" and count > 0:
                history.setdefault(kind, []).append(count)
            days.append(day)
            statuses.append(status)
            shown.append(count)
        last_kind = history.get(True) or next(iter(history.values()), [])
        return _Judged(
            days=days,
            statuses=statuses,
            counts=shown,
            latest_date=latest_date,
            latest_count=counts.get(latest_date) if latest_date else None,
            normal=recent_normal(last_kind),
            has_data=latest_date is not None,
        )

    def _judge_periods(
        self, spec: DatasetSpec, counts: Mapping[str, int], now: datetime, today: date
    ) -> _Judged:
        """One expected cell per period, on the day its statutory deadline falls."""
        stored = sorted(label for label, count in counts.items() if count > 0)
        if not stored:
            return _Judged([], [], [], None, None, None, False)
        labels = _labels_from(spec, stored[0], today)
        history: list[int] = []
        days: list[date] = []
        statuses: list[CellStatus] = []
        shown: list[int] = []
        for label in labels:
            due_day = period_due_date(spec.schedule, label)
            due = period_due(spec.schedule, label)
            if due_day is None or due_day > today:
                continue
            count = counts.get(label, 0)
            status = classify_cell(
                count=count,
                due=due,
                now=now,
                today=today,
                normal=recent_normal(history),
                due_day=due_day,
                check_partial=spec.check_partial,
            )
            if status == "complete" and count > 0:
                history.append(count)
            days.append(due_day)
            statuses.append(status)
            shown.append(count)
        latest_label = stored[-1]
        # Periods after the newest stored one whose deadline has passed without data.
        behind = sum(
            1
            for label in labels
            if label > latest_label
            and (due := period_due(spec.schedule, label)) is not None
            and due <= now
        )
        return _Judged(
            days=days,
            statuses=statuses,
            counts=shown,
            # The last day the newest period covers, never a (possibly future) deadline.
            latest_date=min(period_end(spec.schedule.calendar, latest_label) or today, today),
            latest_count=counts[latest_label],
            normal=recent_normal(history[:-1]) if len(history) > 1 else None,
            has_data=True,
            note=f"最新一期：{latest_label}",
            lag=behind,
            latest_period=latest_label,
        )

    def _summarise(
        self,
        spec: DatasetSpec,
        judged: _Judged,
        window: list[date],
        now: datetime,
        today: date,
        closed: frozenset[date],
    ) -> tuple[DatasetHealth, list[Problem]]:
        periodic = spec.cadence in PERIODIC
        run = missing_run(judged.statuses)
        partial = partial_run(judged.statuses)
        since = run_start(judged.days, judged.statuses, run)
        expected = [s for s in judged.statuses if s in ("complete", "partial", "missing")]
        latest_status = expected[-1] if expected else None
        level: Level = dataset_level(
            run=run,
            latest_status=latest_status,
            has_data=judged.has_data,
            periodic=periodic,
            partial=partial,
        )

        by_day = {
            day: (status, count)
            for day, status, count in zip(judged.days, judged.statuses, judged.counts, strict=True)
        }
        cells = [
            DayCell(
                day=day,
                status=by_day.get(day, ("not_expected", 0))[0],
                count=by_day.get(day, ("not_expected", 0))[1],
            )
            for day in window
        ]
        age: int | None = None
        if judged.lag is not None:
            age = judged.lag
        elif judged.latest_date is not None:
            owed = sessions_after(spec.schedule.calendar, judged.latest_date, today)
            if spec.schedule.calendar == "weekly":
                # Weeks whose data was due by now and has not been stored.
                age = sum(
                    1 for day in owed if (due := weekly_due(day, closed)) is not None and due <= now
                )
            else:
                age = sum(
                    1
                    for day in owed
                    if (due := daily_due(spec.schedule, day, closed)) is not None and due <= now
                )

        health = DatasetHealth(
            key=spec.key,
            name=spec.name,
            group=spec.group,
            origin=spec.origin,
            cadence=spec.cadence,
            cadence_note=spec.cadence_note,
            level=level,
            latest_date=judged.latest_date,
            age_sessions=age,
            lag_unit="period" if periodic else "session",
            latest_period=judged.latest_period,
            missing_run=run,
            missing_since=since,
            latest_count=judged.latest_count,
            normal_count=None if judged.normal is None else round(judged.normal),
            note=" ／ ".join(part for part in (spec.note, judged.note) if part) or None,
            days=cells,
        )
        problems: list[Problem] = []
        if level != "ok":
            problems.append(_dataset_problem(spec, health, periodic, partial))
        return health, problems

    # --- sources --------------------------------------------------------------------------------

    def _sources(
        self,
        facts: SourceFacts,
        window: list[date],
        today: date,
        now: datetime,
        shioaji_usage: Mapping[str, Mapping[date, int]] | None,
    ) -> list[SourceHealth]:
        out: list[SourceHealth] = []

        # PTT: every run is logged, so requests, blocks and failures are exact.
        ptt_until = facts.ptt_blocked_until
        out.append(
            SourceHealth(
                key="ptt_stock",
                name="PTT 股票板",
                mode="requests",
                cap=self.caps.ptt_daily,
                cap_note="每天請求上限；被擋時暫停 12 小時以上",
                blocked_now=ptt_until is not None and ptt_until > now,
                blocked_until=ptt_until if ptt_until and ptt_until > now else None,
                days=[
                    SourceDay(
                        day=day,
                        requests=facts.ptt.get(day, _NO_RUNS).requests,
                        blocked=facts.ptt.get(day, _NO_RUNS).blocked,
                        errors=facts.ptt.get(day, _NO_RUNS).failed,
                    )
                    for day in window
                ],
            )
        )

        # News feeds: only today's counter is kept (reset every day).
        feeds_by_source: dict[str, tuple[str, list]] = {}
        for feed in facts.feeds:
            if feed.source.startswith(REGULATOR_FEED_PREFIX):
                key, name = REGULATOR_FEED
            else:
                key, name = FEEDS.get(feed.source, OTHER_FEED)
            feeds_by_source.setdefault(key, (name, []))[1].append(feed)
        for source in sorted(feeds_by_source):
            feed_name, feeds = feeds_by_source[source]
            blocked = [f for f in feeds if f.blocked_until and f.blocked_until > now]
            until = max((f.blocked_until for f in blocked if f.blocked_until), default=None)
            today_requests = sum(f.requests_count for f in feeds if f.requests_day == today)
            out.append(
                SourceHealth(
                    key=source,
                    name=feed_name,
                    mode="requests",
                    cap=self.caps.regulator_daily if source == REGULATOR_FEED[0] else None,
                    cap_note=(
                        "每天請求上限（與新聞來源分開計算）"
                        if source == REGULATOR_FEED[0]
                        else f"所有新聞來源合計每天上限 {self.caps.news_feeds_daily} 次"
                    ),
                    blocked_now=bool(blocked),
                    blocked_until=until,
                    note="只保留當天的請求數，前幾天沒有紀錄",
                    days=[
                        SourceDay(
                            day=day,
                            requests=today_requests if day == today else None,
                            blocked=len(blocked) if day == today else None,
                            errors=(
                                len([f for f in feeds if f.error_streak > 0 and f not in blocked])
                                if day == today
                                else None
                            ),
                        )
                        for day in window
                    ],
                )
            )

        # LLM: usage counters per user per day.
        out.append(
            SourceHealth(
                key="llm",
                name="AI 模型（LLM）",
                mode="requests",
                cap=None,
                cap_note=f"每位使用者每天 {self.caps.llm_per_user_daily} 次",
                note="登入使用者的 AI 分析次數合計",
                days=[
                    SourceDay(day=day, requests=facts.llm_requests.get(day, 0)) for day in window
                ],
            )
        )

        # Broker quote API budget (Redis, kept two days), only when the caller could read it.
        for kind, cap in (
            ("kbars", self.caps.shioaji_kbars_session),
            ("ticks", self.caps.shioaji_ticks_session),
        ):
            used = (shioaji_usage or {}).get(kind)
            if used is None:
                continue
            out.append(
                SourceHealth(
                    key=f"shioaji_{kind}",
                    name=f"券商即時報價 API（{'分鐘線' if kind == 'kbars' else '逐筆'}）",
                    mode="requests",
                    cap=cap,
                    cap_note="每個交易時段的上限；另有每 10 秒 40 次的限制",
                    note="只保留最近兩天的計數",
                    days=[SourceDay(day=day, requests=used.get(day)) for day in window],
                )
            )

        # Everything else records only the outcome of each fetch, never the request itself.
        grouped: dict[str, tuple[str, dict[date, tuple[int, int]]]] = {}
        for source, by_day in facts.coverage.items():
            if source in INTERNAL_COVERAGE:
                continue
            key, name = (source, SOURCE_NAMES[source]) if source in SOURCE_NAMES else OTHER_COVERAGE
            merged = grouped.setdefault(key, (name, {}))[1]
            for day, (ok, empty) in by_day.items():
                had = merged.get(day, (0, 0))
                merged[day] = (had[0] + ok, had[1] + empty)
        for source in sorted(grouped):
            coverage_name, per_day = grouped[source]
            out.append(
                SourceHealth(
                    key=source,
                    name=coverage_name,
                    mode="records",
                    note="沒有記錄請求次數與被擋次數，這裡是每天的收錄紀錄筆數（成功＋空白）",
                    days=[
                        SourceDay(day=day, records=sum(per_day.get(day, (0, 0)))) for day in window
                    ],
                )
            )
        out.append(
            SourceHealth(
                key="sync_jobs",
                name="個股同步工作",
                mode="records",
                note="使用者與排程要求的個股資料同步；失敗代表向交易所取資料失敗",
                days=[
                    SourceDay(
                        day=day,
                        records=sum(facts.sync_jobs.get(day, (0, 0))),
                        errors=facts.sync_jobs.get(day, (0, 0))[1],
                    )
                    for day in window
                ],
            )
        )
        return out

    def _source_problems(self, sources: list[SourceHealth], now: datetime) -> list[Problem]:
        found: list[Problem] = []
        for source in sources:
            if source.blocked_now:
                until = (
                    f"，到 {source.blocked_until.astimezone(TAIPEI):%m-%d %H:%M} 前暫停連線"
                    if source.blocked_until
                    else ""
                )
                found.append(
                    Problem(
                        key=f"source:{source.key}",
                        name=source.name,
                        level="watch",
                        since=None,
                        missed=0,
                        message=f"{source.name}目前被對方擋下{until}",
                    )
                )
            elif source.cap and source.days and (source.days[-1].requests or 0) >= source.cap:
                found.append(
                    Problem(
                        key=f"source:{source.key}",
                        name=source.name,
                        level="watch",
                        since=source.days[-1].day,
                        missed=0,
                        message=f"{source.name}今天的請求已用完上限（{source.cap} 次）",
                    )
                )
        return found


# --- helpers -----------------------------------------------------------------------------------


def _labels_from(spec: DatasetSpec, first: str, today: date) -> list[str]:
    """Period labels from ``first`` on, as far as their deadline can have passed."""
    labels: list[str] = []
    if spec.schedule.calendar == "monthly":
        year, month = (int(part) for part in first.split("-"))
        while date(year, month, 1) <= today:
            labels.append(f"{year:04d}-{month:02d}")
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    else:
        year_text, quarter_text = first.split("Q")
        year, quarter = int(year_text), int(quarter_text)
        while year <= today.year:
            labels.append(f"{year}Q{quarter}")
            year, quarter = (year + 1, 1) if quarter == 4 else (year, quarter + 1)
    return labels


def period_end(calendar_kind: str, label: str) -> date | None:
    """The last day covered by the period ``label`` (month ``YYYY-MM`` / quarter ``YYYYQn``)."""
    try:
        if calendar_kind == "monthly":
            year, month = (int(part) for part in label.split("-"))
            return date(year, month, calendar.monthrange(year, month)[1])
        if calendar_kind == "quarterly":
            year_text, quarter_text = label.split("Q")
            month = int(quarter_text) * 3
            return date(int(year_text), month, calendar.monthrange(int(year_text), month)[1])
    except (ValueError, IndexError):
        return None
    return None


def _disabled_health(spec: DatasetSpec, window: list[date]) -> DatasetHealth:
    """A dataset whose collector is switched off: shown, never judged, never a problem."""
    return DatasetHealth(
        key=spec.key,
        name=spec.name,
        group=spec.group,
        origin=spec.origin,
        cadence=spec.cadence,
        cadence_note=spec.cadence_note,
        level="ok",
        latest_date=None,
        age_sessions=None,
        lag_unit="period" if spec.cadence in PERIODIC else "session",
        disabled=True,
        missing_run=0,
        missing_since=None,
        latest_count=None,
        normal_count=None,
        note=spec.note,
        days=[DayCell(day=day, status="disabled", count=0) for day in window],
    )


def _dataset_problem(
    spec: DatasetSpec, health: DatasetHealth, periodic: bool, partial: int = 0
) -> Problem:
    run = health.missing_run
    if run > 0 and health.missing_since is not None:
        if periodic:
            message = (
                f"{spec.name}：應收的 {run} 期資料已過法定期限仍未收到，"
                f"最早從 {health.missing_since:%Y-%m-%d} 起"
            )
        else:
            message = (
                f"{spec.name}：從 {health.missing_since:%m-%d} 起，"
                f"連續 {run} 個應有資料的日子沒有收到"
            )
    elif health.latest_date is None:
        message = f"{spec.name}：還沒有收過任何資料"
    elif partial >= PARTIAL_ALERT_RUN:
        message = (
            f"{spec.name}：連續 {partial} 個交易日的筆數明顯少於平常（約 {health.normal_count}）"
        )
    else:
        message = (
            f"{spec.name}：最近一天的筆數（{health.latest_count}）"
            f"明顯少於平常（約 {health.normal_count}）"
        )
    return Problem(
        key=spec.key,
        name=spec.name,
        level=health.level,
        since=health.missing_since,
        missed=run,
        message=message,
    )


def _summary(overall: Level, problems: list[Problem]) -> str:
    if overall == "ok":
        return "所有資料集都按時收到，沒有發現缺漏。"
    alerts = [p for p in problems if p.level == "alert"]
    if alerts:
        return f"有 {len(alerts)} 項資料已經中斷或逾期，請盡快檢查。"
    return f"有 {len(problems)} 項資料需要留意。"
