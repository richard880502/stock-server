"""The factor study keeps the snapshots it has built: resuming, extending and rebuilding."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pytest
from strategy_lab_support import DAYS, SESSIONS, ranked_market, series

from quant_signal.application import factor_study as study_module
from quant_signal.application import factor_study_inputs as inputs_module
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.factor_study import (
    STUDY_NOTES,
    FactorStudyService,
    complete_sessions,
    latest_study,
    study_due,
)
from quant_signal.application.factor_study_benchmark import cap_weighted, etf_forwards
from quant_signal.application.factor_study_inputs import input_fingerprints
from quant_signal.application.factor_study_ports import StudyPostponed
from quant_signal.application.screener import ScreenerSnapshotService, market_day_complete
from quant_signal.application.strategy_lab import panel_state
from quant_signal.domain.etf import EtfDay
from quant_signal.domain.factor_study import FactorStudyReport
from quant_signal.domain.models import FetchCoverage, RiskFlag
from quant_signal.domain.short_data import ShortLendingDay
from quant_signal.quant import factor_study as maths
from quant_signal.quant.strategy_panel import PanelRow

START = datetime(2027, 4, 1, 3, 0, tzinfo=UTC)


class Screener(ScreenerSnapshotService):
    """Records which dates were actually built."""

    def __init__(self, repo) -> None:
        super().__init__(repo)
        self.built: list[date] = []

    async def build(self, trading_date):
        self.built.append(trading_date)
        return await super().build(trading_date)


async def run(repo, *, minutes: int = 0, stop_after: int | None = None):
    """One study run at ``START + minutes``; ``stop_after`` ends it after that many builds."""
    screener = Screener(repo)
    service = FactorStudyService(
        repo,
        screener,
        clock=lambda: START + timedelta(minutes=minutes),
        should_stop=lambda: stop_after is not None and len(screener.built) >= stop_after,
    )
    return await service.run(), screener.built


def sample_days(days: list[date]) -> list[date]:
    return [days[i] for i in maths.sample_indexes(days)]


def numbers(report: FactorStudyReport) -> dict:
    """What the report says, without which run said it."""
    return report.model_dump(mode="json", exclude={"id", "computed_at"})


async def test_an_interrupted_run_resumes_without_building_finished_dates_again() -> None:
    repo = await ranked_market()
    report, first = await run(repo, stop_after=5)
    assert report is None and len(first) == 5
    assert (await panel_state(repo)).available is False
    report, second = await run(repo, minutes=1)
    assert report is not None
    assert not set(first) & set(second)
    assert sorted([*first, *second]) == sample_days(DAYS)
    assert (await panel_state(repo)).available
    assert {batch for batch, _ in repo.panel_store} == {report.id}

    whole, _ = await run(await ranked_market(), minutes=1)
    assert numbers(report) == numbers(whole)


async def test_a_run_with_nothing_new_builds_nothing_and_says_the_same() -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    again, built = await run(repo, minutes=1)
    assert built == [] and again.id != first.id
    assert numbers(again) == numbers(first)
    assert again.stale_dates == 0


async def test_the_lab_keeps_the_published_history_while_a_rebuild_is_half_done(
    monkeypatch,
) -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    monkeypatch.setattr(inputs_module, "SNAPSHOT_REVISION", 99)
    assert await study_due(repo) is True
    stopped, built = await run(repo, minutes=1, stop_after=4)
    assert stopped is None and len(built) == 4
    state = await panel_state(repo)
    assert state.available and state.batch == first.id
    assert await repo.panel_day_count(first.id) == first.params.sample_dates


async def test_a_changed_definition_builds_every_date_again(monkeypatch) -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    assert await study_due(repo) is False
    monkeypatch.setattr(inputs_module, "SNAPSHOT_REVISION", 99)
    again, built = await run(repo, minutes=1)
    assert built == sample_days(DAYS)
    assert again.definition != first.definition


async def test_changed_preset_rules_measure_again_on_the_stored_snapshots(monkeypatch) -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    monkeypatch.setattr(study_module, "TOP_N", 10)
    assert await study_due(repo) is True
    again, built = await run(repo, minutes=1)
    assert built == [] and again.rules != first.rules
    assert again.presets[0].avg_count <= 10


async def add_days(repo, days: list[date]) -> None:
    rows = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        rows += series(f"{1000 + n}{suffix}", days, [0.0004 * (n - 30)] * len(days))
    await repo.upsert_market_stock_days(rows)


async def test_a_new_day_adds_only_its_own_date() -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    monday = DAYS[-1] + timedelta(days=3)
    await add_days(repo, [monday])
    again, built = await run(repo, minutes=1)
    assert built == [monday]
    assert again.as_of == monday
    assert again.params.sample_dates == first.params.sample_dates + 1
    # the running week's date moves on; the finished weeks stay
    tuesday = monday + timedelta(days=1)
    await add_days(repo, [tuesday])
    later, built = await run(repo, minutes=2)
    assert built == [tuesday]
    assert later.params.sample_dates == again.params.sample_dates
    assert monday not in await repo.panel_days(later.id)


async def market_history(repo, days: int, at: datetime) -> None:
    await repo.record_fetch_coverage(
        [
            FetchCoverage(
                source="twse_official",
                dataset="market_stock_day",
                symbol="TW",
                period=f"d{index}",
                status="ok",
                row_count=60,
                fetched_at=at,
            )
            for index in range(days)
        ]
    )


async def test_older_history_adds_dates_and_outdated_ones_wait_for_the_fill_to_rest() -> None:
    repo = await ranked_market()
    older = [day - timedelta(weeks=60) for day in DAYS[-60:]]
    first, _ = await run(repo)
    await add_days(repo, older)  # prepended: every look-back below 260 sessions grows
    await market_history(repo, 60, START + timedelta(minutes=5))

    busy, built = await run(repo, minutes=6)
    new = [day for day in sample_days([*older, *DAYS]) if day not in sample_days(DAYS)]
    assert built == new
    assert busy.params.first_day == new[0]
    assert busy.params.sample_dates == len(new) + first.params.sample_dates
    assert busy.stale_dates == first.params.sample_dates
    assert await study_due(repo, START + timedelta(minutes=7)) is False

    quiet = START + timedelta(hours=1)
    assert await study_due(repo, quiet) is True
    rested, built = await run(repo, minutes=60)
    # everything that saw less than the data now holds is built again, the added dates too
    assert set(built) >= set(sample_days(DAYS))
    assert rested.stale_dates == 0
    assert await study_due(repo, quiet + timedelta(hours=1)) is False

    fresh = await ranked_market()
    await add_days(fresh, older)
    await market_history(fresh, 60, START + timedelta(minutes=5))
    whole, _ = await run(fresh, minutes=60)
    assert numbers(rested) == numbers(whole)


async def test_a_date_that_gains_the_full_look_back_is_rebuilt_even_during_a_fill(
    monkeypatch,
) -> None:
    monkeypatch.setattr(inputs_module, "HISTORY_SESSIONS", 80)
    repo = await ranked_market()
    await run(repo)
    await add_days(repo, [day - timedelta(weeks=60) for day in DAYS[-60:]])
    await market_history(repo, 60, START)
    report, built = await run(repo, minutes=1)
    # dates that now have 80 sessions behind them; those that already did are left alone
    short = [day for day in sample_days(DAYS) if DAYS.index(day) + 1 < 80]
    assert set(short) <= set(built)
    assert not set(built) & {day for day in sample_days(DAYS) if DAYS.index(day) + 1 >= 80}
    assert report.stale_dates == 0


async def test_a_growing_fill_is_extended_once_a_day_without_waiting_for_quiet() -> None:
    repo = await ranked_market()
    await run(repo)
    later = START + timedelta(hours=25)
    await market_history(repo, 12, later - timedelta(minutes=1))
    assert await study_due(repo, START + timedelta(hours=1)) is False
    assert await study_due(repo, later) is True


async def test_a_full_report_covers_every_stored_session_and_says_which_period() -> None:
    repo = await ranked_market()
    report, _ = await run(repo)
    notes = (await latest_study(repo)).notes
    assert len(notes) == len(STUDY_NOTES)
    assert report.params.first_day.isoformat() in notes[-1]
    assert report.params.last_day.isoformat() in notes[-1]
    assert "一年半" not in "".join(notes)


async def test_complete_sessions_agrees_with_the_day_by_day_rule() -> None:
    repo = await ranked_market()
    lone = DAYS[-1] + timedelta(days=3)  # only one market published
    await repo.upsert_market_stock_days(series("1001.TW", [lone], [0.0]))
    calendar = await repo.market_session_calendar(date.max, SESSIONS * 2)
    expected = [day for day in [*DAYS, lone] if market_day_complete(calendar, day)]
    assert await complete_sessions(repo) == expected == DAYS


def etf(days: list[date]) -> list[EtfDay]:
    return [
        EtfDay(
            symbol="0050.TW",
            name="元大台灣50",
            market="TW",
            trading_date=day,
            open=100.0,
            high=101.0,
            low=99.0,
            close=101.0,
            change=1.0,  # +1% every session
            volume=1,
            turnover_value=1.0,
            trades=1,
            available_at=datetime.combine(day, time(10), tzinfo=UTC),
            source="twse_official",
        )
        for day in days
    ]


async def test_the_report_sets_the_universe_beside_holding_0050() -> None:
    repo = await ranked_market()
    await repo.upsert_etf_days(etf(DAYS[-60:]))
    report, _ = await run(repo)
    by_day = {item.day: item for item in report.benchmarks}
    assert sorted(by_day) == sample_days(DAYS)
    assert by_day[sample_days(DAYS)[0]].etf_0050_pct == {}  # before its stored history
    known = by_day[sample_days(DAYS)[-3]].etf_0050_pct
    assert known["5"] == pytest.approx((1.01**5 - 1) * 100, abs=1e-3)
    assert all(item.cap_weighted_pct == {} for item in report.benchmarks)  # no share counts
    record = next(r for r in report.benchmark_summary if r.key == "etf_0050" and r.horizon == 5)
    assert record.dates > 0 and record.return_pct == pytest.approx(known["5"], abs=1e-3)


def test_a_gap_in_the_etf_history_gives_no_return_for_that_window() -> None:
    aligned = np.full(70, 0.01)
    aligned[10] = np.nan
    assert set(etf_forwards(aligned, 0)) == {"5"}
    assert set(etf_forwards(aligned, 11)) == {"5", "20"}


def row(symbol: str, cap: float | None) -> PanelRow:
    metrics = {} if cap is None else {"market_cap": cap}
    return PanelRow(symbol, symbol, "TW", 1.0, metrics, (), {}, None)


def test_the_weighted_market_needs_most_stocks_to_have_a_market_value() -> None:
    rows = [row("a", 3.0), row("b", 1.0)]
    forwards = np.array([[0.1, np.nan, np.nan], [-0.1, 0.2, np.nan]])
    assert cap_weighted(rows, forwards) == {"5": 5.0, "20": 20.0}
    assert cap_weighted([row("a", 3.0), row("b", None)], forwards) == {}


def test_a_report_stored_before_these_fields_still_loads() -> None:
    old = {
        "id": "11111111-1111-1111-1111-111111111111",
        "version": "screener_v3",
        "as_of": "2026-12-04",
        "computed_at": "2026-12-05T00:00:00Z",
        "params": {
            "step": 5,
            "lag": 1,
            "horizons": [5],
            "buckets": 5,
            "min_turnover": 1.0,
            "top_n": 20,
            "cost_pct": 0.585,
            "early_share": 0.6,
            "first_day": "2025-08-01",
            "last_day": "2026-12-04",
            "split_day": "2026-01-02",
            "sample_dates": 10,
        },
        "universe_names": 1,
        "universe_return_pct": {},
        "metrics": [],
        "presets": [],
    }
    report = FactorStudyReport.model_validate(old)
    assert report.definition is None and report.stale_dates == 0 and report.benchmarks == []


async def test_a_publish_that_copied_only_part_of_its_days_is_abandoned(monkeypatch) -> None:
    repo = await ranked_market()
    first, _ = await run(repo)
    copy = repo.copy_panel_days

    async def lossy(batch, sources):  # another run pruned one source in between
        await copy(batch, dict(list(sources.items())[1:]))

    monkeypatch.setattr(repo, "copy_panel_days", lossy)
    report, _ = await run(repo, minutes=1)
    assert report is None
    assert (await repo.latest_factor_study(study_module.VERSION)).id == first.id
    assert (await panel_state(repo)).batch == first.id and (await panel_state(repo)).available


async def test_a_report_missing_some_of_its_days_is_due() -> None:
    repo = await ranked_market()
    report, _ = await run(repo)
    del repo.panel_store[(report.id, sample_days(DAYS)[0])]
    assert await study_due(repo) is True


async def test_only_one_run_goes_at_a_time() -> None:
    repo = await ranked_market()
    async with repo.study_lock() as held:
        assert held
        with pytest.raises(StudyPostponed):
            await run(repo)
    report, _ = await run(repo)
    assert report is not None


async def test_a_postponed_run_is_tried_again_at_the_next_check(monkeypatch) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from quant_signal.workers import sync as worker

    repo = await ranked_market()

    @asynccontextmanager
    async def scope():
        repo.session = SimpleNamespace(rollback=None)
        yield repo

    monkeypatch.setattr(worker, "repository_scope", scope)
    monkeypatch.setattr(worker, "_study_attempt", {"at": START})
    async with repo.study_lock():
        await worker._run_study()
    assert worker._study_attempt["at"] == datetime.min.replace(tzinfo=UTC)


async def test_a_run_that_ran_out_of_time_goes_on_at_the_next_check(monkeypatch) -> None:
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from quant_signal.workers import sync as worker

    repo = await ranked_market()

    @asynccontextmanager
    async def scope():
        repo.session = SimpleNamespace(rollback=None)
        yield repo

    class Slow:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def run(self) -> None:
            await asyncio.sleep(60)

    monkeypatch.setattr(worker, "repository_scope", scope)
    monkeypatch.setattr(worker, "FactorStudyService", Slow)
    monkeypatch.setattr(worker, "STUDY_TIMEOUT", timedelta(seconds=0.01))
    monkeypatch.setattr(worker, "_study_attempt", {"at": START})
    await worker._run_study()
    assert worker._study_attempt["at"] == datetime.min.replace(tzinfo=UTC)


async def test_a_snapshot_built_before_its_data_settled_is_built_once_more() -> None:
    repo = await ranked_market()
    newest = DAYS[-1]
    evening = datetime.combine(newest, time(20), tzinfo=TAIPEI)
    morning = evening + timedelta(hours=13)

    async def at(moment: datetime) -> list[date]:
        screener = Screener(repo)
        await FactorStudyService(repo, screener, clock=lambda: moment).run()
        return screener.built

    assert await at(evening) == sample_days(DAYS)
    assert await at(morning) == [newest]
    assert await at(morning + timedelta(hours=1)) == []


async def fingerprints(repo):
    calendar = await repo.market_session_calendar(date.max, SESSIONS * 2)
    return await input_fingerprints(repo, calendar, sample_days(DAYS))


async def changed_dates(repo, change) -> list[date]:
    before = await fingerprints(repo)
    await change()
    after = await fingerprints(repo)
    return [day for day in before if before[day] != after[day]]


def stored(repo, symbol: str, day: date):
    return repo.market_stock_days[(symbol, day, "twse_official")]


async def test_margin_balances_arriving_later_change_the_fingerprint() -> None:
    repo = await ranked_market()
    day = DAYS[60]

    async def margin() -> None:
        row = stored(repo, "1001.TW", day)
        await repo.upsert_market_stock_days([row.model_copy(update={"margin_balance": 5})])

    assert await changed_dates(repo, margin) == [d for d in sample_days(DAYS) if d >= day]


async def test_one_exchange_catching_up_on_an_old_day_changes_the_fingerprint() -> None:
    repo = await ranked_market()
    day = DAYS[60]
    for symbol in [s for s, d, _ in repo.market_stock_days if d == day and s.endswith(".TWO")]:
        held = repo.market_stock_days.pop((symbol, day, "twse_official"))

    async def arrive() -> None:
        await repo.upsert_market_stock_days([held])

    assert await changed_dates(repo, arrive) == [d for d in sample_days(DAYS) if d >= day]


async def test_a_feed_day_gaining_rows_long_ago_changes_the_fingerprint() -> None:
    repo = await ranked_market()
    day = DAYS[10]  # far outside the recent window of the later dates
    stamp = datetime.combine(day, time(12), tzinfo=UTC)

    def lending(symbol: str) -> ShortLendingDay:
        return ShortLendingDay(
            symbol=symbol,
            trading_date=day,
            sbl_balance=1,
            source="twse_official",
            available_at=stamp,
        )

    await repo.upsert_short_lending([lending("1001.TW")])

    async def other_exchange() -> None:
        await repo.upsert_short_lending([lending("1000.TWO")])

    assert sample_days(DAYS)[-1] in await changed_dates(repo, other_exchange)


async def test_a_new_risk_flag_changes_only_the_dates_that_can_see_it() -> None:
    repo = await ranked_market()
    day = DAYS[100]

    async def flag() -> None:
        await repo.upsert_risk_flags(
            [
                RiskFlag(
                    symbol="1001.TW",
                    kind="attention",
                    start_date=day,
                    reason="x",
                    source="twse_official",
                    available_at=datetime.combine(day, time(12), tzinfo=UTC),
                )
            ]
        )

    assert await changed_dates(repo, flag) == [d for d in sample_days(DAYS) if d >= day]


def test_independent_windows_are_counted_in_sessions_not_in_sample_dates() -> None:
    sessions = [date(2026, 1, 1) + timedelta(days=n) for n in range(200)]
    # weekly-like dates where some weeks have only three sessions
    positions = [0, 5, 8, 11, 16, 21, 26, 31, 36, 41, 46, 51]
    days = [maths.PickDay(sessions[p], 5, 0.01, 0.0, 0.5) for p in positions]
    at = {day: index for index, day in enumerate(sessions)}
    kept = maths.summarize_selection(
        "x", 20, days, split_day=sessions[30], positions=at
    ).independent_dates
    assert kept == 3  # sessions 0, 21 and 41; every fourth date would have taken 16 too


async def test_the_report_gives_the_step_that_came_out() -> None:
    repo = await ranked_market()
    report, _ = await run(repo)
    assert report.params.step == 5
