"""The data-health report on synthetic facts (fake repository), and the catalogue's integrity."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_signal.application.data_health import DataHealthService, SourceCaps
from quant_signal.application.data_health_catalogue import (
    BY_KEY,
    DATASETS,
    EXCLUDED_TABLES,
    PERIODIC,
    disabled_keys,
)
from quant_signal.application.data_health_ports import (
    DailySeries,
    FeedFact,
    PttDay,
    SourceFacts,
)
from quant_signal.infrastructure.db.models import Base
from quant_signal.quant.paper_calendar import is_trading_day

TAIPEI = ZoneInfo("Asia/Taipei")


class FakeRepository:
    def __init__(self, daily=None, periods=None, closed=(), facts=None):
        self.daily = daily or {}
        self.periods = periods or {}
        self.closed = set(closed)
        self.facts = facts or SourceFacts()
        self.calls: list[str] = []

    async def health_daily_counts(self, measures, start, end):
        self.calls.append("daily")
        return {key: self.daily.get(key, DailySeries()) for key in measures}

    async def health_period_counts(self, measures, since):
        self.calls.append("period")
        self.since = since
        return {key: self.periods.get(key, {}) for key in measures}

    async def health_closed_days(self, start, end):
        self.calls.append("closed")
        return self.closed

    async def health_source_facts(self, start, end, today, sources):
        self.calls.append("sources")
        self.sources = sources
        return self.facts


def run(repo, now, days=30, disabled=frozenset(), **kwargs):
    service = DataHealthService(repo, SourceCaps(**kwargs), disabled)
    return asyncio.run(service.report(now=now, days=days))


def at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, TAIPEI)


def trading_days(start: date, end: date) -> list[date]:
    out, day = [], start
    while day <= end:
        if is_trading_day(day):
            out.append(day)
        day += timedelta(days=1)
    return out


def series(counts: dict[date, int]) -> DailySeries:
    return DailySeries(counts=counts)


def dataset(report, key):
    return next(d for d in report.datasets if d.key == key)


def statuses(report, key) -> dict[date, str]:
    return {cell.day: cell.status for cell in dataset(report, key).days}


MON = date(2026, 12, 7)
FIRST = date(2026, 9, 1)


def prices(missing=(), partial=(), upto=date(2026, 12, 4)) -> DailySeries:
    counts = {}
    for day in trading_days(FIRST, upto):
        if day in missing:
            continue
        counts[day] = 700 if day in partial else 1950
    return series(counts)


def test_a_healthy_dataset_is_ok_and_weekends_are_not_expected():
    report = run(FakeRepository({"market_prices": prices()}), at(MON, time(18)))
    health = dataset(report, "market_prices")
    assert health.level == "ok"
    assert health.latest_date == date(2026, 12, 4)
    assert health.age_sessions == 0
    states = statuses(report, "market_prices")
    assert states[date(2026, 12, 5)] == states[date(2026, 12, 6)] == "not_expected"
    assert states[date(2026, 12, 4)] == "complete"
    # Monday 18:00 is before the 19:00 due time: expected later today
    assert states[MON] == "pending"
    assert [c.day for c in health.days] == [report.days[i] for i in range(30)]
    assert len(report.days) == 30 and report.days[-1] == MON


def test_a_day_is_missing_only_after_it_was_due():
    repo = FakeRepository({"market_prices": prices()})
    assert statuses(run(repo, at(MON, time(18))), "market_prices")[MON] == "pending"
    assert statuses(run(repo, at(MON, time(19, 5))), "market_prices")[MON] == "missing"


def test_holidays_and_unscheduled_closures_are_not_expected():
    # 10-09 is a calendar holiday; 10-14 is a closure only the exchanges' records reveal
    counts = prices().counts
    counts.pop(date(2026, 10, 14))
    repo = FakeRepository({"market_prices": series(counts)}, closed={date(2026, 10, 14)})
    states = statuses(run(repo, at(MON, time(20)), days=90), "market_prices")
    assert states[date(2026, 10, 9)] == "not_expected"
    assert states[date(2026, 10, 14)] == "not_expected"
    assert dataset(run(repo, at(MON, time(20)), days=90), "market_prices").level != "alert"


def test_partial_day_and_gap_counting():
    gap = {date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)}
    repo = FakeRepository({"market_prices": prices(missing=gap, partial={date(2026, 11, 20)})})
    report = run(repo, at(MON, time(10)))
    states = statuses(report, "market_prices")
    assert states[date(2026, 11, 20)] == "partial"
    assert states[date(2026, 12, 2)] == states[date(2026, 12, 3)] == "missing"
    health = dataset(report, "market_prices")
    # the weekend and the still-pending Monday neither add to the run nor end it
    assert health.missing_run == 3 and health.missing_since == date(2026, 12, 2)
    assert health.level == "alert"
    # 12-04 has rows again, so the gap before it is not current
    repo = FakeRepository({"market_prices": prices(missing={date(2026, 12, 2), date(2026, 12, 3)})})
    assert dataset(run(repo, at(MON, time(10))), "market_prices").missing_run == 0
    problem = next(p for p in report.problems if p.key == "market_prices")
    assert problem.level == "alert" and problem.missed == 3
    assert problem.since == date(2026, 12, 2)
    assert report.overall == "alert"


def test_age_in_sessions_counts_due_sessions_after_the_latest_stored_day():
    repo = FakeRepository({"market_prices": prices(upto=date(2026, 12, 2))})
    report = run(repo, at(MON, time(20)))
    health = dataset(report, "market_prices")
    assert health.latest_date == date(2026, 12, 2)
    assert health.age_sessions == 3  # Thursday, Friday and Monday (due at 19:00) have not arrived


def test_a_lagging_dataset_is_not_missing_before_it_is_due():
    # Day trading is final two sessions later: on Monday night Thursday's rows are not due
    # until Monday 23:30 and Friday's not until Tuesday.
    counts = {d: 1000 for d in trading_days(FIRST, date(2026, 12, 2))}
    repo = FakeRepository({"day_trade": series(counts)})
    evening = run(repo, at(MON, time(20)))
    states = statuses(evening, "day_trade")
    assert states[date(2026, 12, 3)] == "pending"
    assert states[date(2026, 12, 4)] == "not_expected"
    assert dataset(evening, "day_trade").level == "ok"
    late = run(repo, at(MON, time(23, 45)))
    assert statuses(late, "day_trade")[date(2026, 12, 3)] == "missing"


def test_a_dataset_that_stopped_long_ago_is_missing_not_unknown():
    stopped = DailySeries(counts={}, earliest_any=date(2026, 1, 5), latest_any=date(2026, 6, 30))
    report = run(FakeRepository({"market_prices": stopped}), at(MON, time(20)))
    health = dataset(report, "market_prices")
    assert health.level == "alert"
    assert health.latest_date == date(2026, 6, 30)
    assert health.missing_run > 10


def test_a_dataset_that_never_stored_anything_needs_attention_but_is_not_a_gap():
    report = run(FakeRepository(), at(MON, time(20)))
    health = dataset(report, "market_prices")
    assert health.level == "watch" and health.missing_run == 0 and health.latest_date is None
    assert all(c.status == "not_expected" for c in health.days)
    assert next(p for p in report.problems if p.key == "market_prices").message.endswith("任何資料")


def test_days_before_collection_began_are_not_gaps():
    counts = {d: 1990 for d in trading_days(date(2026, 11, 23), date(2026, 12, 4))}
    report = run(FakeRepository({"foreign_holding": series(counts)}), at(MON, time(10)))
    states = statuses(report, "foreign_holding")
    assert states[date(2026, 11, 10)] == "not_expected"
    assert states[date(2026, 11, 24)] == "complete"
    assert dataset(report, "foreign_holding").level == "ok"


def test_continuous_datasets_compare_weekends_with_weekends():
    counts = {}
    day = FIRST
    while day <= date(2026, 12, 6):
        counts[day] = 350 if is_trading_day(day) else 90
        day += timedelta(days=1)
    report = run(FakeRepository({"news_feeds": series(counts)}), at(MON, time(8)))
    states = statuses(report, "news_feeds")
    assert states[date(2026, 12, 6)] == "complete"  # 90 on a Sunday is normal for a Sunday
    assert states[date(2026, 12, 5)] == "complete"
    counts[date(2026, 12, 3)] = 100  # a trading day with a third of the usual articles
    report = run(FakeRepository({"news_feeds": series(counts)}), at(MON, time(8)))
    assert statuses(report, "news_feeds")[date(2026, 12, 3)] == "partial"


def test_monthly_revenue_is_due_on_the_statutory_deadline():
    periods = {"monthly_revenue": {"2026-08": 1860, "2026-09": 1866}}
    # Oct figures are due on 11-10: on the 10th still pending, from the 11th missing
    pending = run(FakeRepository(periods=periods), at(date(2026, 11, 10), time(15)))
    assert statuses(pending, "monthly_revenue")[date(2026, 11, 10)] == "pending"
    assert dataset(pending, "monthly_revenue").level == "ok"
    missed = run(FakeRepository(periods=periods), at(date(2026, 11, 12), time(9)))
    health = dataset(missed, "monthly_revenue")
    assert statuses(missed, "monthly_revenue")[date(2026, 11, 10)] == "missing"
    assert health.level == "alert" and health.missing_run == 1
    assert health.missing_since == date(2026, 11, 10)
    assert "2026-09" in (health.note or "")
    arrived = {"monthly_revenue": {**periods["monthly_revenue"], "2026-10": 1989}}
    ok = run(FakeRepository(periods=arrived), at(date(2026, 11, 12), time(9)))
    assert dataset(ok, "monthly_revenue").level == "ok"
    assert statuses(ok, "monthly_revenue")[date(2026, 11, 10)] == "complete"
    # November's figures are not due before 12-10
    assert statuses(ok, "monthly_revenue")[date(2026, 11, 12)] == "not_expected"


def test_quarterly_statements_follow_the_filing_deadlines():
    periods = {"quarterly_financials": {"2026Q1": 1984, "2026Q2": 1986}}
    # Q3 deadline is 11-14 (a Saturday), rolled to Monday 11-16
    assert (
        dataset(
            run(FakeRepository(periods=periods), at(date(2026, 11, 16), time(10))),
            "quarterly_financials",
        ).level
        == "ok"
    )
    late = run(FakeRepository(periods=periods), at(date(2026, 11, 17), time(10)))
    assert dataset(late, "quarterly_financials").level == "alert"


def test_weekly_shareholding_cells_sit_on_the_week_ending_session():
    counts = {date(2026, 11, 20): 1990, date(2026, 11, 27): 1991}
    repo = FakeRepository({"tdcc_shareholding": series(counts)})
    report = run(repo, at(date(2026, 12, 5), time(10)))
    states = statuses(report, "tdcc_shareholding")
    assert states[date(2026, 12, 4)] == "not_expected"  # published over the weekend: not yet due
    late = run(repo, at(date(2026, 12, 7), time(13)))
    assert statuses(late, "tdcc_shareholding")[date(2026, 12, 4)] == "missing"
    assert dataset(late, "tdcc_shareholding").level == "alert"


def test_sources_report_requests_caps_and_blocks():
    now = at(MON, time(12))
    facts = SourceFacts(
        coverage={"twse_official": {date(2026, 12, 4): (6, 1)}},
        sync_jobs={date(2026, 12, 4): (50, 2)},
        ptt={date(2026, 12, 4): PttDay(runs=3, requests=118, blocked=1, failed=0)},
        ptt_blocked_until=now + timedelta(hours=5),
        feeds=[
            FeedFact("rss:cna.com.tw", "u1", "ok", 200, MON, 30, None, 0, now),
            FeedFact(
                "google_news_rss", "u2", "blocked", 429, MON, 0, now + timedelta(hours=2), 2, None
            ),
        ],
        llm_requests={date(2026, 12, 4): 7},
    )
    report = run(FakeRepository(facts=facts), now, ptt_daily=120)
    by_key = {s.key: s for s in report.sources}
    ptt = by_key["ptt_stock"]
    day = next(d for d in ptt.days if d.day == date(2026, 12, 4))
    assert (day.requests, day.blocked, ptt.cap, ptt.blocked_now) == (118, 1, 120, True)
    assert by_key["news:google"].blocked_now
    cna = by_key["news:cna"]
    assert cna.days[-1].requests == 30 and cna.days[0].requests is None  # only today is kept
    assert by_key["llm"].days[-4].requests == 7
    twse = by_key["twse_official"]
    assert twse.mode == "records"
    assert next(d for d in twse.days if d.day == date(2026, 12, 4)).records == 7
    assert next(d for d in by_key["sync_jobs"].days if d.day == date(2026, 12, 4)).errors == 2
    blocked_problems = [p for p in report.problems if p.key.startswith("source:")]
    assert {p.key for p in blocked_problems} == {"source:ptt_stock", "source:news:google"}
    assert all(p.level == "watch" for p in blocked_problems)


def test_a_spent_request_budget_is_reported():
    now = at(MON, time(12))
    facts = SourceFacts(ptt={MON: PttDay(runs=4, requests=120)})
    report = run(FakeRepository(facts=facts), now, ptt_daily=120)
    assert any(p.key == "source:ptt_stock" and "上限" in p.message for p in report.problems)


def test_the_report_asks_storage_a_fixed_number_of_times():
    repo = FakeRepository()
    run(repo, at(MON, time(12)), days=60)
    # one call per kind of table: the queries are grouped inside, never per day or per dataset
    assert sorted(repo.calls) == ["closed", "daily", "period", "sources"]


# --- fix round: disabled collectors, partial, accruing days, periods, privacy, closures -------


def test_a_switched_off_collector_is_shown_disabled_and_never_a_problem():
    report = run(
        FakeRepository(), at(MON, time(20)), disabled=frozenset({"market_prices", "ptt_stock"})
    )
    for key in ("market_prices", "ptt_stock"):
        health = dataset(report, key)
        assert health.disabled and health.level == "ok" and health.missing_run == 0
        assert {c.status for c in health.days} == {"disabled"}
        assert all(p.key != key for p in report.problems)
    # an active dataset with no data at all is still reported
    assert not dataset(report, "valuation").disabled


def test_the_settings_flags_switch_catalogued_datasets_off():
    from quant_signal.settings import Settings

    default = disabled_keys(Settings())
    off = disabled_keys(
        Settings(
            quotes_enabled=False,
            social_ptt_enabled=False,
            international_night_enabled=False,
            international_fred_enabled=False,
            short_data_sbl_enabled=False,
            short_data_dividend_enabled=False,
            official_events_enabled=False,
            derivatives_enabled=False,
        )
    )
    assert {
        "minute_bars",
        "ptt_stock",
        "short_lending",
        "dividends",
        "material_events",
        "ex_rights",
        "risk_flags",
        "futures_institutional",
        "intl_sp500",
        "intl_nasdaq100",
        "intl_spx_night",
        "intl_tx_night",
    } <= off
    assert "market_prices" not in off and off > default


def test_a_lasting_drop_never_becomes_the_normal_and_reaches_alert_on_the_third_day():
    # 1950 rows a day, then 1000: partial from the first low day on, however long it lasts
    low_from = date(2026, 11, 19)  # 11+ sessions before Monday 12-07
    counts = {d: (1000 if d >= low_from else 1950) for d in trading_days(FIRST, date(2026, 12, 4))}
    long_run = run(FakeRepository({"market_prices": series(counts)}), at(MON, time(10)))
    health = dataset(long_run, "market_prices")
    assert health.normal_count == 1950
    states = statuses(long_run, "market_prices")
    assert states[date(2026, 12, 4)] == "partial" and states[low_from] == "partial"
    assert health.level == "alert"
    # day by day: 留意 on days one and two, 異常 on the third consecutive partial day
    levels = []
    for upto in (date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)):
        cut = {d: c for d, c in counts.items() if d <= upto}
        report = run(
            FakeRepository({"market_prices": series(cut)}), at(upto + timedelta(days=1), time(8))
        )
        levels.append(dataset(report, "market_prices").level)
    assert levels == ["watch", "watch", "alert"]


def test_a_single_partial_day_among_complete_ones_stays_watch():
    counts = {d: 1950 for d in trading_days(FIRST, date(2026, 12, 4))}
    counts[date(2026, 12, 4)] = 900
    report = run(FakeRepository({"market_prices": series(counts)}), at(MON, time(10)))
    assert dataset(report, "market_prices").level == "watch"


def test_todays_article_count_is_not_partial_until_the_day_is_over():
    counts = {}
    day = FIRST
    while day <= date(2026, 12, 6):
        counts[day] = 200
        day += timedelta(days=1)
    counts[MON] = 60  # 13:00 Monday: 60 of the ~200 articles so far
    report = run(FakeRepository({"news_feeds": series(counts)}), at(MON, time(13)))
    health = dataset(report, "news_feeds")
    assert statuses(report, "news_feeds")[MON] == "pending"
    assert health.level == "ok" and all(p.key != "news_feeds" for p in report.problems)
    # the same low count on a finished day is partial
    counts[date(2026, 12, 4)] = 60
    done = run(FakeRepository({"news_feeds": series(counts)}), at(MON, time(13)))
    assert statuses(done, "news_feeds")[date(2026, 12, 4)] == "partial"


def test_periodic_lag_counts_periods_not_sessions():
    dec5 = at(date(2026, 12, 5), time(10))
    # monthly: October stored, November is not due before 12-10: up to date
    monthly = run(
        FakeRepository(periods={"monthly_revenue": {"2026-09": 1866, "2026-10": 1989}}), dec5
    )
    health = dataset(monthly, "monthly_revenue")
    assert health.lag_unit == "period" and health.age_sessions == 0
    assert health.latest_period == "2026-10"
    assert health.latest_date == date(2026, 10, 31) and health.level == "ok"
    # a month later November is overdue: one period behind
    behind = run(
        FakeRepository(periods={"monthly_revenue": {"2026-09": 1866, "2026-10": 1989}}),
        at(date(2026, 12, 12), time(10)),
    )
    assert dataset(behind, "monthly_revenue").age_sessions == 1
    # weekly: on a Wednesday the Friday before is stored and nothing else is due
    counts = {date(2026, 11, 20): 1990, date(2026, 11, 27): 1991, date(2026, 12, 4): 1992}
    weekly = run(
        FakeRepository({"tdcc_shareholding": series(counts)}), at(date(2026, 12, 9), time(10))
    )
    wk = dataset(weekly, "tdcc_shareholding")
    assert wk.lag_unit == "period" and wk.age_sessions == 0 and wk.level == "ok"
    # quarterly latest date is the quarter's end, never a future deadline
    quarterly = run(
        FakeRepository(periods={"quarterly_financials": {"2026Q1": 1984, "2026Q2": 1986}}),
        at(date(2026, 9, 2), time(10)),
    )
    q = dataset(quarterly, "quarterly_financials")
    assert q.latest_date == date(2026, 6, 30) and q.latest_date <= date(2026, 9, 2)
    # the stored latest date of a period dataset is never in the future
    for spec in DATASETS:
        if spec.cadence in ("monthly", "quarterly"):
            label = "2026-11" if spec.cadence == "monthly" else "2026Q3"
            health = dataset(run(FakeRepository(periods={spec.key: {label: 1}}), dec5), spec.key)
            assert health.latest_date is not None and health.latest_date <= date(2026, 12, 5)


def test_a_thin_night_series_is_not_missing_on_a_night_the_file_had_no_row_for_it():
    days = trading_days(date(2026, 9, 2), MON)
    leader = series({d: 1 for d in days})
    thin = series({d: 1 for d in days if d.day % 4 != 0})  # several nights without a row
    report = run(
        FakeRepository({"intl_tx_night": leader, "intl_spx_night": thin}), at(MON, time(12))
    )
    health = dataset(report, "intl_spx_night")
    assert health.level == "ok" and health.missing_run == 0
    # when the leader is missing too, the day still counts
    both = series({d: 1 for d in days if d != MON})
    gap = run(FakeRepository({"intl_tx_night": both, "intl_spx_night": both}), at(MON, time(12)))
    assert dataset(gap, "intl_spx_night").missing_run == 1


def test_the_regulator_feeds_are_one_named_source_with_their_own_cap_not_news():
    now = at(MON, time(12))
    facts = SourceFacts(
        feeds=[
            FeedFact("fsc:press", "https://regulator.example/a", "ok", 200, MON, 3, None, 0, now),
            FeedFact("fsc:penalty", "https://regulator.example/b", "ok", 200, MON, 3, None, 0, now),
        ],
    )
    report = run(FakeRepository(facts=facts), now)
    assert [s for s in report.sources if s.key == "news:other"] == []
    (fsc,) = [s for s in report.sources if s.key == "regulator:fsc"]
    assert fsc.name == "金管會公告 RSS" and fsc.cap == 24
    assert fsc.days[-1].requests == 6
    assert "fsc:" not in report.model_dump_json()


def test_unnamed_feeds_and_unknown_sources_get_generic_opaque_entries():
    now = at(MON, time(12))
    secret_host = "rss:feeds.corp.internal.example"
    facts = SourceFacts(
        coverage={
            "twse_official": {date(2026, 12, 4): (1, 0)},
            "vendor_x_private": {date(2026, 12, 4): (2, 1)},
            "vendor_y_private": {date(2026, 12, 4): (3, 0)},
        },
        feeds=[
            FeedFact(
                secret_host, "http://feeds.corp.internal.example/a", "ok", 200, MON, 5, None, 0, now
            ),
            FeedFact(
                "rss:other.internal.example",
                "http://x/y",
                "blocked",
                429,
                MON,
                7,
                now + timedelta(hours=1),
                3,
                None,
            ),
        ],
    )
    report = run(FakeRepository(facts=facts), now)
    other = [s for s in report.sources if s.key == "news:other"]
    assert len(other) == 1 and other[0].name == "其他新聞來源"
    assert other[0].days[-1].requests == 12  # counts summed
    unknown = [s for s in report.sources if s.key == "coverage:other"]
    assert len(unknown) == 1 and unknown[0].name == "其他來源"
    assert next(d for d in unknown[0].days if d.day == date(2026, 12, 4)).records == 6
    text = report.model_dump_json()
    for leak in ("internal.example", "rss:", "vendor_x_private", "vendor_y_private", "corp"):
        assert leak not in text


def test_inferred_closures_are_listed_and_not_expected():
    repo = FakeRepository(
        {"market_prices": prices()}, closed={date(2026, 10, 23), date(2025, 1, 2)}
    )
    report = run(repo, at(MON, time(20)), days=60)
    assert report.inferred_closures == [date(2026, 10, 23)]  # only those inside the window
    assert report.last_days(10).inferred_closures == []


# --- catalogue integrity -----------------------------------------------------------------------


def test_catalogue_keys_are_unique_and_named():
    keys = [d.key for d in DATASETS]
    assert len(keys) == len(set(keys)) == len(BY_KEY)
    for spec in DATASETS:
        assert spec.name and spec.group and spec.origin and spec.cadence_note
        assert (spec.cadence in PERIODIC) == (spec.schedule.calendar in PERIODIC)


def test_every_catalogued_measure_points_at_a_real_column():
    for spec in DATASETS:
        measure = spec.measure
        if measure.kind == "coverage":
            assert measure.coverage is not None
            continue
        table = Base.metadata.tables[measure.table or ""]
        names = [measure.column, measure.distinct, measure.nonzero]
        names += [name for name, _ in measure.where] + list(measure.period_columns)
        for name in filter(None, names):
            assert name in table.c, f"{spec.key}: {measure.table}.{name}"


def test_every_stored_table_is_catalogued_or_left_out_on_purpose():
    measured = {d.measure.table for d in DATASETS if d.measure.table}
    covered = measured | set(EXCLUDED_TABLES)
    stored = {
        name
        for name in Base.metadata.tables
        if not name.startswith(("paper_", "ai_advice", "minute_bars_", "alembic"))
    }
    assert stored - covered == set(), "add these tables to the data-health catalogue"
    assert set(EXCLUDED_TABLES) <= stored
