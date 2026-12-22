"""The factor study service on a tiny synthetic market where the right answer is known."""

from __future__ import annotations

import math
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application import factor_study as study_module
from quant_signal.application.factor_study import (
    HOLD_SESSIONS,
    KEEP_REPORTS,
    STUDY_NOTES,
    TOP_N,
    FactorStudyService,
    build_curves,
)
from quant_signal.application.screener import ScreenerSnapshotService
from quant_signal.domain.factor_study import FactorStudyReport
from quant_signal.domain.models import FetchCoverage, MarketStockDay
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import factor_study as maths
from quant_signal.quant.screener import VERSION


def _weekdays(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


def _series(
    symbol: str, days: list[date], returns: list[float], *, turnover: float = 5e8
) -> list[MarketStockDay]:
    """One stock whose daily return on ``days[i]`` is exactly ``returns[i]``."""
    rows: list[MarketStockDay] = []
    previous = 100.0
    for day, value in zip(days, returns, strict=True):
        close = previous * (1 + value)
        rows.append(
            MarketStockDay(
                symbol=symbol,
                name=f"股{symbol[:4]}",
                market="TWO" if symbol.endswith(".TWO") else "TW",
                trading_date=day,
                open=close,
                high=close * 1.001,
                low=close * 0.999,
                close=close,
                volume=1_000_000,
                turnover_value=turnover,
                change=close - previous,
                available_at=datetime.combine(day, time(10), tzinfo=UTC),
                source="twse_official",
            )
        )
        previous = close
    return rows


def _service(repo: MemoryQuantRepository) -> FactorStudyService:
    return FactorStudyService(
        repo,
        ScreenerSnapshotService(repo),
        clock=lambda: datetime(2027, 1, 1, tzinfo=UTC),
    )


SESSIONS = 130
DAYS = _weekdays(date(2027, 3, 26), SESSIONS)


@pytest.fixture
async def ranked_market() -> MemoryQuantRepository:
    """60 stocks, each with a constant daily return that rises with its number: whatever
    ordered them yesterday orders them tomorrow, so a trailing-return metric must rank the
    forward returns perfectly."""
    repo = MemoryQuantRepository()
    rows: list[MarketStockDay] = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        rows += _series(f"{1000 + n}{suffix}", DAYS, [0.0004 * (n - 30)] * SESSIONS)
    await repo.upsert_market_stock_days(rows)
    return repo


async def test_a_metric_that_orders_the_next_returns_has_ic_one(ranked_market) -> None:
    report = await _service(ranked_market).run()
    assert report is not None and report.version == VERSION
    sessions = DAYS
    indexes = maths.sample_indexes(sessions)
    assert report.params.sample_dates == len(indexes)
    assert report.as_of == sessions[-1] and report.params.first_day == sessions[indexes[0]]
    assert report.params.split_day == sessions[indexes[maths.split_index(len(indexes))]]
    assert report.universe_names == 60

    by_key = {(m.key, m.horizon): m for m in report.metrics}
    for horizon in (5, 20):
        record = by_key[("ret_20d", horizon)]
        assert record.kind == "metric"
        assert record.ic_mean == pytest.approx(1.0)
        assert record.ic_positive_share == 1.0
        assert record.ic_early == pytest.approx(1.0) and record.ic_late == pytest.approx(1.0)
        assert record.bucket_excess_pct == sorted(record.bucket_excess_pct)
        assert record.spread_pct > 0 and record.names == 60
    # a family score and the composite are measured as scores
    assert by_key[("momentum", 20)].kind == "score"
    assert by_key[("momentum", 20)].ic_mean == pytest.approx(1.0)
    assert by_key[("composite", 20)].kind == "score"
    # 130 sessions leave too few sample dates with a 60-session outcome
    assert ("ret_20d", 60) not in by_key
    # the universe return is the mean forward return of all 60: positive on average here
    assert set(report.universe_return_pct) >= {"5", "20"}


async def test_a_preset_that_picks_the_best_stocks_beats_the_universe(ranked_market) -> None:
    report = await _service(ranked_market).run()
    assert report is not None
    balanced = {p.horizon: p for p in report.presets if p.key == "balanced"}
    assert balanced[20].excess_pct > 0 and balanced[20].win_share == 1.0
    assert balanced[20].avg_count == 20
    assert balanced[20].hit_share == 1.0
    # the list is the first 20 of the preset's own ordering over all rows
    assert balanced[5].dates >= maths.MIN_DATES


async def test_every_preset_list_gets_an_equity_curve_held_and_rebalanced(
    ranked_market, monkeypatch
) -> None:
    monkeypatch.setattr(study_module.build_curves, "__kwdefaults__", {"min_periods": 3})
    report = await _service(ranked_market).run()
    assert report is not None
    indexes = maths.sample_indexes(DAYS)
    curves = {curve.key: curve for curve in report.curves}
    balanced = curves["balanced"]
    assert balanced.hold_sessions == HOLD_SESSIONS and balanced.top_n == TOP_N
    # bought at the close of the session after the first sample date that has a list (the
    # composite needs more history than the first few have); both series start at 1
    first = balanced.points[0]
    start = next(n for n, i in enumerate(indexes) if DAYS[i + maths.LAG] == first.day)
    assert 0 < start < 6
    assert (first.equity, first.benchmark) == (pytest.approx(1.0, abs=0.002), 1.0)
    assert balanced.points[-1].day == DAYS[-1]
    # one switch every 20 sessions = every 4th sample date
    assert balanced.rebalances == len(indexes[start::4])
    assert balanced.periods == balanced.rebalances
    # the best 20 of stocks with constant returns beat the average of all 60, every period
    assert balanced.excess_return_pct > 0 and balanced.period_win_share == 1.0
    assert balanced.cost_paid_pct > 0
    # the same rules started one, two and three sample dates later
    assert len(balanced.start_excess_pct) == 3
    assert all(value > 0 for value in balanced.start_excess_pct)
    # the list measured on dates when the market fell is carried through to the report
    record = next(p for p in report.presets if p.key == "balanced" and p.horizon == 20)
    assert record.up_market_dates + record.down_market_dates == record.dates


WINNERS = tuple(f"11{n:02d}.TW" for n in range(5))


def _two_sided_market(sessions: int) -> tuple[list[date], dict[str, np.ndarray]]:
    """Five stocks up 1% a day and five down 1% a day."""
    days = _weekdays(date(2027, 3, 26), sessions)
    daily = {symbol: np.full(sessions, 0.01) for symbol in WINNERS}
    daily |= {f"12{n:02d}.TW": np.full(sessions, -0.01) for n in range(5)}
    return days, daily


def test_a_curve_holds_the_list_against_the_whole_universe_without_looking_ahead() -> None:
    days, daily = _two_sided_market(30)
    for symbol in WINNERS:  # a jump on the sample date and on the purchase session
        daily[symbol][0] = daily[symbol][1] = 0.5  # must not be earned
    curves = build_curves(
        days, daily, [(days[0], tuple(daily))], {"winner": [(days[0], WINNERS)]}, min_periods=1
    )
    assert [curve.key for curve in curves] == ["winner"]
    curve = curves[0]
    assert curve.points[0].day == days[1] and curve.points[-1].day == days[-1]
    held = 28  # sessions after the purchase at the close of days[1]
    buy_cost = 0.1425 / 100
    assert curve.points[-1].equity == pytest.approx((1 - buy_cost) * 1.01**held, rel=1e-5)
    # the universe held in equal weights from the same close, weights drifting, no costs
    assert curve.points[-1].benchmark == pytest.approx((1.01**held + 0.99**held) / 2, rel=1e-4)
    assert curve.rebalances == 1 and curve.start_excess_pct == []
    assert curve.excess_return_pct == pytest.approx(
        curve.total_return_pct - curve.benchmark_return_pct, abs=1e-3
    )


def test_a_curve_starts_when_the_preset_first_lists_enough_stocks() -> None:
    days, daily = _two_sided_market(120)
    sample_days = days[0:100:5]
    universe = [(day, tuple(daily)) for day in sample_days]
    # nothing to list on the first six sample dates (its data begins later), then five stocks
    late = [(day, () if i < 6 else WINNERS) for i, day in enumerate(sample_days)]
    thin = [(day, WINNERS[:2]) for day in sample_days]  # never enough to measure
    curves = build_curves(days, daily, universe, {"late": late, "thin": thin}, min_periods=3)
    assert [curve.key for curve in curves] == ["late"]
    curve = curves[0]
    # it does not sit in cash against the benchmark for the first thirty sessions
    assert curve.points[0].day == days[31]
    assert (curve.points[0].equity, curve.points[0].benchmark) == (pytest.approx(1, abs=0.002), 1)
    assert curve.excess_return_pct > 0
    # the same list bought one, two and three sample dates later
    assert len(curve.start_excess_pct) == 3
    # too few holding periods to show: left out
    assert build_curves(days, daily, universe, {"late": late}, min_periods=5) == []


async def test_forward_returns_never_use_the_snapshot_day_or_the_entry_session(
    ranked_market,
) -> None:
    """A jump on the snapshot day or on the entry session is not earned by a holding that
    starts at the entry close; the first earned session is the one after entry, the last is
    the exit session itself."""
    repo = MemoryQuantRepository()
    days = DAYS[:100]
    snapshot = 50  # index of the snapshot day
    entry = snapshot + maths.LAG
    horizon = 5
    jump_at = {
        "1000.TW": snapshot,  # the snapshot day's own return
        "1001.TW": entry,  # the entry session's own return
        "1002.TW": entry + 1,  # first earned session
        "1003.TW": entry + horizon,  # the exit session: earned
        "1004.TW": entry + horizon + 1,  # after the exit: not earned
    }
    rows: list[MarketStockDay] = []
    for symbol, at in jump_at.items():
        returns = [0.0] * len(days)
        returns[at] = 0.10
        rows += _series(symbol, days, returns)
    rows += _series("2000.TWO", days, [0.0] * len(days))  # both markets must be complete
    await repo.upsert_market_stock_days(rows)

    service = _service(repo)
    sessions = await service.complete_sessions()
    assert sessions == days
    table, _daily = await service.forward_returns(sessions, [entry])
    column = list(maths.HORIZONS).index(horizon)
    assert table["1000.TW"][0, column] == pytest.approx(0.0)
    assert table["1001.TW"][0, column] == pytest.approx(0.0)
    assert table["1002.TW"][0, column] == pytest.approx(0.10)
    assert table["1003.TW"][0, column] == pytest.approx(0.10)
    assert table["1004.TW"][0, column] == pytest.approx(0.0)
    assert table["2000.TWO"][0, column] == pytest.approx(0.0)


async def test_a_missing_session_is_no_return_and_missing_ends_are_unknown() -> None:
    repo = MemoryQuantRepository()
    days = DAYS[:60]
    gap = 30
    rows = _series("1000.TW", days, [0.01] * len(days))
    rows = [row for row in rows if row.trading_date != days[gap]]  # no row that day
    for filler in ("1500.TW", "1501.TW", "1502.TW"):  # keep the gap day complete for TW
        rows += _series(filler, days, [0.0] * len(days))
    rows += _series("2000.TWO", days, [0.0] * len(days))
    late = _series("3000.TW", days[45:], [0.01] * 15)  # listed late: nothing before day 45
    await repo.upsert_market_stock_days([*rows, *late])
    service = _service(repo)
    sessions = await service.complete_sessions()
    assert sessions == days
    table, _daily = await service.forward_returns(sessions, [27, 40, 46, 58])
    h5 = list(maths.HORIZONS).index(5)
    # the missing session counts as 0 inside the window ...
    assert table["1000.TW"][0, h5] == pytest.approx(1.01**4 - 1)
    # ... a normal window has all five
    assert table["1000.TW"][1, h5] == pytest.approx(1.01**5 - 1)
    # exit session past the newest stored one: unknown
    assert np.isnan(table["1000.TW"][3, h5])
    # a stock with no row on the entry session: unknown; with one: known
    assert np.isnan(table["3000.TW"][1, h5])
    assert table["3000.TW"][2, h5] == pytest.approx(1.01**5 - 1)


async def test_a_day_only_one_market_published_is_carried_into_the_next_session() -> None:
    repo = MemoryQuantRepository()
    days = DAYS[:60]
    hole = 44
    rows = _series("1000.TW", days, [0.01] * len(days))
    for filler in ("1500.TW", "1501.TW", "1502.TW"):
        rows += _series(filler, days, [0.0] * len(days))
    otc = [row for row in _series("2000.TWO", days, [0.0] * len(days))]
    otc = [row for row in otc if row.trading_date != days[hole]]  # TWO never published it
    await repo.upsert_market_stock_days([*rows, *otc])
    service = _service(repo)
    sessions = await service.complete_sessions()
    assert sessions == [day for day in days if day != days[hole]]
    table, daily = await service.forward_returns(sessions, [41])
    h5 = list(maths.HORIZONS).index(5)
    # five sessions after the entry span six trading days: the listed stock's move on the
    # day that is not a session is not lost
    assert table["1000.TW"][0, h5] == pytest.approx(1.01**6 - 1)
    assert daily["1000.TW"][44] == pytest.approx(1.01**2 - 1)


async def test_a_run_releases_its_reads_and_stops_when_told(ranked_market) -> None:
    released: list[int] = []

    async def release() -> None:
        released.append(1)

    service = FactorStudyService(
        ranked_market, ScreenerSnapshotService(ranked_market), release=release
    )
    assert await service.run() is not None
    # after planning, after every snapshot built, after the history pass and after every
    # sample date measured
    assert len(released) == 2 + 2 * len(maths.sample_indexes(DAYS))

    stopping = FactorStudyService(
        ranked_market,
        ScreenerSnapshotService(ranked_market),
        should_stop=lambda: len(released) > 0,
    )
    before = await ranked_market.latest_factor_study(VERSION)
    assert await stopping.run() is None
    assert await ranked_market.latest_factor_study(VERSION) == before  # nothing stored


async def test_a_preset_designed_on_this_history_reports_the_dates_after_it(
    ranked_market, monkeypatch
) -> None:
    indexes = maths.sample_indexes(DAYS)
    designed = DAYS[indexes[-8]]
    monkeypatch.setattr(study_module, "PRESET_DESIGNED_ON", {"balanced": designed})
    report = await _service(ranked_market).run()
    assert report is not None
    record = next(p for p in report.presets if p.key == "balanced" and p.horizon == 5)
    assert record.designed_on == designed
    # the sample dates after it that already have a 5-session outcome
    assert 0 < record.after_design_dates < 8
    assert record.excess_after_design_pct is not None and record.excess_after_design_pct > 0
    other = next(p for p in report.presets if p.key != "balanced")
    assert other.designed_on is None and other.after_design_dates == 0


async def test_a_report_says_how_far_each_list_had_risen_when_it_was_chosen(
    ranked_market,
) -> None:
    report = await _service(ranked_market).run()
    assert report is not None
    records = [record for record in report.presets if record.key == "balanced"]
    assert records
    for record in records:
        assert isinstance(record.entry_ret_20d_pct, float)
        assert math.isfinite(record.entry_ret_20d_pct)
        assert record.entry_ret_20d_pct == records[0].entry_ret_20d_pct
        assert record.entry_ret_60d_pct == records[0].entry_ret_60d_pct
    universe = report.universe_entry_ret_pct
    assert isinstance(universe, dict) and "20" in universe
    assert set(universe) <= {"20", "60"}
    assert all(isinstance(value, float) for value in universe.values())


async def test_a_report_measures_each_list_at_longer_sizes(ranked_market) -> None:
    report = await _service(ranked_market).run()
    assert report is not None
    assert report.preset_sizes
    keys = {preset["key"] for preset in study_module.PRESETS}
    for record in report.preset_sizes:
        assert record.top_n in study_module.WIDER_SIZES
        assert record.horizon in maths.HORIZONS
        assert record.key in keys
        assert 0 <= record.win_share <= 1
    # the longer list begins with the main one, so it holds at least as many stocks
    balanced = {p.horizon: p for p in report.presets if p.key == "balanced"}
    shared = [s for s in report.preset_sizes if s.key == "balanced" and s.horizon in balanced]
    assert shared
    for record in shared:
        assert balanced[record.horizon].avg_count <= record.avg_count <= record.top_n


async def test_a_longer_list_of_the_same_size_repeats_the_main_record(
    ranked_market, monkeypatch
) -> None:
    monkeypatch.setattr(study_module, "WIDER_SIZES", (TOP_N,))
    report = await _service(ranked_market).run()
    assert report is not None
    main = {p.horizon: p for p in report.presets if p.key == "balanced"}
    sizes = {s.horizon: s for s in report.preset_sizes if s.key == "balanced"}
    compared = 0
    for horizon, record in main.items():
        size = sizes.get(horizon)
        if size is None:
            continue
        assert size.dates == record.dates
        assert size.avg_count == record.avg_count
        assert size.excess_pct == record.excess_pct
        assert size.win_share == record.win_share
        assert size.excess_early_pct == record.excess_early_pct
        assert size.excess_late_pct == record.excess_late_pct
        compared += 1
    assert compared  # the same list measured twice gave the same record


async def test_the_study_runs_again_when_a_presets_rules_change(
    ranked_market, monkeypatch
) -> None:
    from quant_signal.application.factor_study import study_due

    report = await _service(ranked_market).run()
    assert report is not None
    assert report.rules == study_module.study_rules()
    assert await study_due(ranked_market) is False
    changed = deepcopy(study_module.PRESETS)
    changed[0]["filters"] = [*changed[0]["filters"], {"key": "ret_20d", "max": 5}]
    monkeypatch.setattr(study_module, "PRESETS", changed)
    assert await study_due(ranked_market) is True


def test_study_rules_follow_the_filters_the_design_dates_and_the_list_size(monkeypatch) -> None:
    base = study_module.study_rules()
    assert isinstance(base, str) and base
    assert study_module.study_rules() == base
    with monkeypatch.context() as m:
        m.setattr(study_module, "TOP_N", TOP_N + 1)
        assert study_module.study_rules() != base
    with monkeypatch.context() as m:
        m.setattr(study_module, "WIDER_SIZES", (30,))
        assert study_module.study_rules() != base
    with monkeypatch.context() as m:
        m.setattr(study_module, "PRESET_DESIGNED_ON", {"balanced": date(2026, 1, 1)})
        assert study_module.study_rules() != base
    with monkeypatch.context() as m:
        changed = deepcopy(study_module.PRESETS)
        changed[0]["order"] = "asc" if changed[0]["order"] == "desc" else "desc"
        m.setattr(study_module, "PRESETS", changed)
        assert study_module.study_rules() != base


async def test_a_report_that_recorded_no_rules_is_redone(ranked_market) -> None:
    from quant_signal.application.factor_study import study_due

    report = await _service(ranked_market).run()
    assert report is not None
    ranked_market.factor_studies.clear()
    await ranked_market.save_factor_study(report.model_copy(update={"rules": None}))
    assert await study_due(ranked_market) is True


async def test_too_few_sessions_gives_no_report() -> None:
    repo = MemoryQuantRepository()
    rows = _series("1000.TW", DAYS[:50], [0.0] * 50) + _series("2000.TWO", DAYS[:50], [0.0] * 50)
    await repo.upsert_market_stock_days(rows)
    assert await _service(repo).run() is None
    assert await repo.latest_factor_study(VERSION) is None
    assert await _service(MemoryQuantRepository()).run() is None


async def test_run_stores_the_report_and_prunes_old_ones(ranked_market) -> None:
    for _ in range(KEEP_REPORTS + 2):
        await _service(ranked_market).run()
    assert len(ranked_market.factor_studies) == KEEP_REPORTS
    stored = await ranked_market.latest_factor_study(VERSION)
    assert isinstance(stored, FactorStudyReport) and stored.metrics and stored.presets
    # an old scoring version is never served
    other = stored.model_copy(update={"id": uuid4(), "version": "screener_v0"})
    await ranked_market.save_factor_study(other)
    await ranked_market.prune_factor_studies(VERSION, KEEP_REPORTS)
    assert await ranked_market.latest_factor_study("screener_v0") is None


def _client(repository):
    async def override():
        return repository

    app.dependency_overrides[get_repository] = override
    return TestClient(app)


async def test_the_study_route_serves_the_current_report_and_the_notes(ranked_market) -> None:
    try:
        with _client(ranked_market) as client:
            empty = client.get("/api/v1/market/screener/study")
            assert empty.status_code == 200
            assert empty.json()["report"] is None and len(empty.json()["notes"]) == len(STUDY_NOTES)
            report = await _service(ranked_market).run()
            assert report is not None
            # a report of an older scoring version is not served
            await ranked_market.save_factor_study(
                report.model_copy(update={"id": uuid4(), "version": "screener_v0"})
            )
            body = client.get("/api/v1/market/screener/study").json()
    finally:
        app.dependency_overrides.clear()
    assert body["report"]["id"] == str(report.id) and body["report"]["version"] == VERSION
    assert set(body["report"]) == {
        "id",
        "version",
        "as_of",
        "computed_at",
        "params",
        "universe_names",
        "universe_return_pct",
        "metrics",
        "presets",
        "curves",
        "history",
        "inputs",
        "universe_entry_ret_pct",
        "preset_sizes",
        "rules",
        "definition",
        "stale_dates",
        "benchmarks",
        "benchmark_summary",
    }
    assert body["notes"][0].startswith("過去表現是用歷史資料回算的結果")


async def test_study_is_due_without_a_report_and_after_five_new_sessions(ranked_market) -> None:
    from quant_signal.application.factor_study import study_due

    assert await study_due(ranked_market) is True
    report = await _service(ranked_market).run()
    assert report is not None and report.as_of == DAYS[-1]
    assert await study_due(ranked_market) is False
    old = report.model_copy(
        update={
            "id": uuid4(),
            "as_of": DAYS[-5],
            "computed_at": report.computed_at + timedelta(days=1),
            "params": report.params.model_copy(update={"sample_dates": 1}),
        }
    )
    ranked_market.factor_studies.clear()
    await ranked_market.save_factor_study(old)
    # a report without stored panel days is due whatever its age (the first run after the
    # strategy lab was added stores them); the stand-in reports below get one stored day
    assert await study_due(ranked_market) is True
    await ranked_market.save_panel_day(old.id, VERSION, DAYS[-5], b"x", 1, old.computed_at)
    assert await study_due(ranked_market) is False  # four sessions after it
    older = old.model_copy(update={"id": uuid4(), "as_of": DAYS[-6]})
    ranked_market.factor_studies.clear()
    await ranked_market.save_factor_study(older)
    await ranked_market.save_panel_day(older.id, VERSION, DAYS[-6], b"x", 1, old.computed_at)
    assert await study_due(ranked_market) is True  # five sessions after it


def test_inputs_grown_needs_ten_more_days_and_a_backfill_that_has_gone_quiet() -> None:
    now = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)
    long_ago, just_now = now - timedelta(hours=3), now - timedelta(minutes=19)
    grown = study_module.inputs_grown
    assert grown({"a": 60}, {"a": (69, long_ago)}, now) is False  # nine more days
    assert grown({"a": 60}, {"a": (70, long_ago)}, now) is True
    assert grown({"a": 60}, {"a": (70, just_now)}, now) is False  # still being filled
    assert grown({"a": 60}, {"a": (70, now - timedelta(minutes=20))}, now) is True
    # another feed fetching right now also means "wait"; a feed the report never saw counts
    # from zero; a feed with no record at all changes nothing
    assert grown({"a": 60}, {"a": (70, long_ago), "b": (3, just_now)}, now) is False
    assert grown({}, {"b": (10, long_ago)}, now) is True
    assert grown({"a": 60}, {"a": (60, long_ago), "b": (0, None)}, now) is False


async def test_the_study_runs_again_after_a_backfill_added_history_to_a_feed(
    ranked_market,
) -> None:
    from quant_signal.application.factor_study import study_due
    from quant_signal.application.factor_study_inputs import INPUT_FEEDS

    source, dataset = INPUT_FEEDS[0]
    fetched = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)

    async def cover(count: int, *, status: str = "ok", at: datetime = fetched) -> None:
        await ranked_market.record_fetch_coverage(
            [
                FetchCoverage(
                    source=source,
                    dataset=dataset,
                    symbol="*",
                    period=f"{status}-{index}",
                    status=status,  # type: ignore[arg-type]
                    row_count=1000 if status == "ok" else 0,
                    fetched_at=at,
                )
                for index in range(count)
            ]
        )

    await cover(3)
    report = await _service(ranked_market).run()
    assert report is not None
    assert report.inputs == {
        **{name: 3 if name == dataset else 0 for _, name in INPUT_FEEDS},
        "market_stock_day_TW": 0,
        "market_stock_day_TWO": 0,
    }
    quiet = fetched + timedelta(hours=1)
    assert await study_due(ranked_market, quiet) is False

    await cover(12)  # nine new days: a normal week or two of live fetches
    await cover(40, status="empty")  # holidays are not history
    assert await study_due(ranked_market, quiet) is False
    await cover(13)
    assert await study_due(ranked_market, fetched + timedelta(minutes=5)) is False  # at work
    assert await study_due(ranked_market, quiet) is True

    later = FactorStudyService(  # a later clock: the newest report is the second one
        ranked_market,
        ScreenerSnapshotService(ranked_market),
        clock=lambda: datetime(2027, 1, 2, tzinfo=UTC),
    )
    again = await later.run()
    assert again is not None and again.inputs is not None and again.inputs[dataset] == 13
    newest = await ranked_market.latest_factor_study(VERSION)
    assert newest is not None and newest.id == again.id
    assert await study_due(ranked_market, quiet) is False


async def test_a_report_that_recorded_no_inputs_is_measured_from_zero(ranked_market) -> None:
    from quant_signal.application.factor_study import study_due
    from quant_signal.application.factor_study_inputs import INPUT_FEEDS

    report = await _service(ranked_market).run()
    assert report is not None
    ranked_market.factor_studies.clear()
    await ranked_market.save_factor_study(report.model_copy(update={"inputs": None}))
    now = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)
    assert await study_due(ranked_market, now) is False  # no feed has any day recorded
    source, dataset = INPUT_FEEDS[-1]
    await ranked_market.record_fetch_coverage(
        [
            FetchCoverage(
                source=source,
                dataset=dataset,
                symbol="*",
                period=f"d{index}",
                status="ok",
                row_count=1000,
                fetched_at=now - timedelta(minutes=5 if index == 9 else 600),
            )
            for index in range(10)
        ]
    )
    assert await study_due(ranked_market, now) is False  # the backfill is still running
    assert await study_due(ranked_market, now + timedelta(minutes=15)) is True


async def test_the_worker_starts_one_study_when_closed_enabled_and_due(monkeypatch) -> None:
    from quant_signal.workers import sync as worker

    started: list[int] = []

    async def fake_run() -> None:
        started.append(1)

    async def due(_repository) -> bool:
        return True

    class Settings:
        factor_study_enabled = True

    settings = Settings()
    monkeypatch.setattr(worker, "_run_study", fake_run)
    monkeypatch.setattr(worker, "study_due", due)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "_study_task", [])
    monkeypatch.setattr(worker, "_study_check", {"at": datetime.min.replace(tzinfo=UTC)})
    monkeypatch.setattr(worker, "_study_attempt", {"at": datetime.min.replace(tzinfo=UTC)})
    sunday = datetime(2027, 3, 28, 3, 0, tzinfo=UTC)  # closed
    open_session = datetime(2027, 3, 26, 2, 0, tzinfo=UTC)  # a Friday, 10:00 in Taipei

    await worker._maybe_run_study(None, open_session)  # market open: not now
    settings.factor_study_enabled = False
    await worker._maybe_run_study(None, sunday)  # disabled
    assert not started
    settings.factor_study_enabled = True
    await worker._maybe_run_study(None, sunday)
    await worker._study_task[0]
    assert started == [1]
    # at most one attempt per six hours, however often the tick comes
    await worker._maybe_run_study(None, sunday + timedelta(hours=1))
    await worker._maybe_run_study(None, sunday + timedelta(hours=5, minutes=59))
    assert started == [1]
    await worker._maybe_run_study(None, sunday + timedelta(hours=6, minutes=1))
    await worker._study_task[0]
    assert started == [1, 1]


async def test_a_failing_study_run_is_logged_and_never_raised(monkeypatch) -> None:
    from quant_signal.workers import sync as worker

    class Boom:
        async def __aenter__(self):
            raise RuntimeError("database gone")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(worker, "repository_scope", lambda: Boom())
    await worker._run_study()  # does not raise


async def test_the_study_looks_only_at_its_newest_sessions(ranked_market) -> None:
    """However much history is stored, a run covers ``max_sessions`` of it and reads no more
    of the prices than that."""
    asked: list[int] = []
    original = ranked_market.iter_market_histories

    def counted(end, sessions):
        asked.append(sessions)
        return original(end, sessions)

    ranked_market.iter_market_histories = counted  # type: ignore[method-assign]
    service = FactorStudyService(
        ranked_market,
        ScreenerSnapshotService(ranked_market),
        clock=lambda: datetime(2027, 1, 1, tzinfo=UTC),
        max_sessions=100,
    )
    report = await service.run()
    assert report is not None
    window = DAYS[-100:]
    assert report.params.first_day == window[maths.sample_indexes(window)[0]]
    assert report.params.last_day == DAYS[-1]
    assert report.params.sample_dates == len(maths.sample_indexes(window))
    assert asked[-1] == 100  # the returns read; the 30 older sessions are left out

    whole = await _service(ranked_market).run()
    assert whole is not None
    assert whole.params.sample_dates == len(maths.sample_indexes(DAYS))
    assert whole.params.first_day < report.params.first_day


def test_a_new_metric_makes_the_stored_study_out_of_date(monkeypatch) -> None:
    """The panel stores every metric, so the study has to run again when one is added."""
    before = study_module.study_rules()
    monkeypatch.setattr(study_module, "METRICS", study_module.METRICS[:-1])
    assert study_module.study_rules() != before
