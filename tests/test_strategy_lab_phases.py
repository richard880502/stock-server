"""Market phases, the industry universe and the market filter in a whole backtest."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import numpy as np
import pytest
from strategy_lab_support import (
    DAYS,
    GOOD_SPEC,
    ME,
    SESSIONS,
    series,
    study_service,
    user,
)

from quant_signal.application import factor_study as study_module
from quant_signal.application.strategy_lab import (
    TIMING_KEY,
    LabInvalid,
    PanelUnavailable,
    StrategyBacktest,
    StrategyLab,
    parse_spec,
    spec_keys,
    spec_out,
)
from quant_signal.domain.models import MarketIndustry
from quant_signal.domain.strategy_lab import StrategyResult
from quant_signal.infrastructure.memory import MemoryQuantRepository

# Rises, falls hard, then rises again: two turns for the zigzag and both sides of the average.
RISE, FALL = 95, 40


@pytest.fixture(autouse=True)
def short_curves(monkeypatch):
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )


def cycle(scale: float) -> list[float]:
    return (
        [0.006 * scale] * RISE
        + [-0.012 * scale] * FALL
        + [0.008 * scale] * (SESSIONS - RISE - FALL)
    )


async def cyclical_market():
    """60 stocks on the same cycle; the even-numbered ones are semiconductors."""
    repo = MemoryQuantRepository()
    rows, industries = [], []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        symbol = f"{1000 + n}{suffix}"
        rows += series(symbol, DAYS, cycle(0.7 + n / 100))
        tech = n % 2 == 0
        industries.append(
            MarketIndustry(
                symbol=symbol,
                market="TWO" if suffix == ".TWO" else "TW",
                industry_code="24" if tech else "17",
                industry_name="半導體業" if tech else "金融保險",
                source="test",
                available_at=datetime(2027, 1, 1, tzinfo=UTC),
            )
        )
    await repo.upsert_market_stock_days(rows)
    await repo.upsert_market_industries(industries)
    report = await study_service(repo).run()
    assert report is not None
    return repo, report


@pytest.fixture
async def market():
    return await cyclical_market()


def spec_of(**changes):
    spec, errors = parse_spec({**GOOD_SPEC, **changes})
    assert errors == [] and spec is not None, errors
    return spec


TIMING = {"kind": "index_above_ma", "window": 20, "confirm": 3}


async def test_the_result_splits_the_window_into_market_phases(market) -> None:
    repo, _report = market
    result = (await StrategyBacktest(repo).run(spec_of(hold_sessions=5))).result
    assert [p.direction for p in result.phases] == ["up", "down", "up"]
    assert result.market_weighting == "equal"  # no share counts in this market
    assert result.market_timing is None
    for before, after in zip(result.phases, result.phases[1:], strict=False):
        assert before.end == after.start
    assert result.phases[0].start == result.curve.points[0].day
    assert result.phases[-1].end == result.curve.points[-1].day
    assert result.phases[1].market_return_pct < -15
    assert len(result.offsets) == 1  # renewed every sample date: one starting week
    total = 1.0
    for phase in result.phases:
        assert phase.excess_pct == pytest.approx(
            phase.strategy_return_pct - phase.market_return_pct, abs=1e-3
        )
        total *= 1 + phase.strategy_return_pct / 100
    assert (total - 1) * 100 == pytest.approx(result.curve.total_return_pct, abs=0.01)


@pytest.mark.parametrize(("universe", "parity"), [("tech", 0), ("non_tech", 1)])
async def test_the_universe_limits_the_list_and_not_the_benchmark(market, universe, parity) -> None:
    repo, _report = market
    everything = (await StrategyBacktest(repo).run(spec_of())).result
    result = (await StrategyBacktest(repo).run(spec_of(universe=universe))).result
    assert result.latest_picks
    assert all(int(p.symbol[:4]) % 2 == parity for p in result.latest_picks)
    assert result.curve.benchmark_return_pct == everything.curve.benchmark_return_pct
    assert any("產業分類" in note for note in result.notes)


async def test_industries_limit_the_list_and_narrow_the_universe(market) -> None:
    repo, _report = market
    for changes, parity in (
        ({"industries": ["金融保險"]}, 1),
        ({"industries": ["半導體業", "金融保險"], "universe": "tech"}, 0),
    ):
        result = (await StrategyBacktest(repo).run(spec_of(**changes))).result
        assert result.latest_picks
        assert all(int(p.symbol[:4]) % 2 == parity for p in result.latest_picks)
        assert any("產業分類" in note for note in result.notes)
    with pytest.raises(PanelUnavailable, match="航運業"):
        await StrategyBacktest(repo).run(spec_of(industries=["航運業"]))


async def test_a_new_strategy_checks_its_industries_and_a_stored_one_keeps_them(market) -> None:
    repo, _report = market
    lab = StrategyLab(repo)
    for changes, message in (
        ({"industries": ["航運業"]}, "只能填官方產業別名稱"),
        ({"industries": ["金融保險"], "universe": "tech"}, "沒有任何交集"),
    ):
        with pytest.raises(LabInvalid, match=message):
            await lab.submit(ME, {**GOOD_SPEC, **changes})
    run = await lab.submit(ME, {**GOOD_SPEC, "industries": ["半導體業"]})
    assert run.spec.industries == ["半導體業"]
    repo.market_industries.clear()  # the stored rules are still shown
    assert (await lab.get(ME, run.id)).spec.industries == ["半導體業"]


async def test_without_an_industry_table_a_limited_universe_cannot_run(market) -> None:
    repo, _report = market
    repo.market_industries.clear()
    with pytest.raises(PanelUnavailable, match="產業分類"):
        await StrategyBacktest(repo).run(spec_of(universe="tech"))


async def test_the_market_filter_holds_cash_through_the_fall(market) -> None:
    repo, report = market
    always = (await StrategyBacktest(repo).run(spec_of(hold_sessions=5))).result
    spec = spec_of(hold_sessions=5, market_filter=TIMING)
    timed = (await StrategyBacktest(repo).run(spec)).result
    timing = timed.market_timing
    assert timing is not None and timing.exits >= 1 and timing.reentries >= 1
    assert 0 < timing.cash_share < 1
    assert timing.periods is None and timing.cash_periods is None
    assert timing.exits == pytest.approx(np.mean([o.exits for o in timed.offsets]))
    assert timing.latest_invested  # the market is rising again at the end
    assert timed.curve.max_drawdown_pct > always.curve.max_drawdown_pct
    assert timed.curve.benchmark_return_pct is not None
    fall = next(p for p in timed.phases if p.direction == "down")
    held = next(p for p in always.phases if p.direction == "down")
    assert fall.strategy_return_pct > held.strategy_return_pct
    assert timed.dates_with_picks <= timed.sample_dates
    assert any("大盤擇時" in note for note in timed.notes)


async def test_the_test_waits_for_the_moving_average_to_exist(market) -> None:
    repo, report = market
    rule = {"kind": "index_above_ma", "window": 60, "confirm": 3}
    result = (await StrategyBacktest(repo).run(spec_of(market_filter=rule))).result
    days = await repo.panel_days(report.id)
    assert result.first_day == next(d for d in days if DAYS.index(d) >= 61)
    assert [item.key for item in result.limited_by] == [TIMING_KEY]
    assert result.sample_dates < result.history_dates


async def test_a_filter_that_never_lets_in_returns_nothing_but_still_compares(market) -> None:
    """A market that only falls after the average exists: every period is cash."""
    repo, _report = market
    rows = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        rows += series(f"{1000 + n}{suffix}", DAYS, [-0.003] * SESSIONS)
    await repo.upsert_market_stock_days(rows)
    result = (await StrategyBacktest(repo).run(spec_of(market_filter=TIMING))).result
    assert result.market_timing.cash_share == 1
    assert result.market_timing.exits == result.market_timing.reentries == 0
    assert not result.market_timing.latest_invested
    assert result.curve.total_return_pct == 0
    assert result.curve.cost_paid_pct == 0
    assert all(h.raw_return_pct == 0 for h in result.horizons)
    assert all(p.strategy_return_pct == 0 for p in result.phases)


async def test_the_headline_and_the_phases_average_every_starting_week(market) -> None:
    repo, _report = market
    result = (await StrategyBacktest(repo).run(spec_of())).result
    assert len(result.offsets) == 4
    for phase in result.phases:
        assert phase.strategy_min_pct <= phase.strategy_return_pct <= phase.strategy_max_pct
    assert result.curve.points[0].day == result.phases[0].start
    # An old timing block (rebalance dates only) still loads.
    old = result.model_dump(mode="json")
    old["market_timing"] = {"periods": 16, "cash_periods": 4, "latest_invested": True}
    assert StrategyResult.model_validate(old).market_timing.cash_periods == 4


# Financials only, the smallest mover first: the reverse of the main list's universe.
DEFENCE = {"universe": "non_tech", "sort": "composite", "order": "asc", "top_n": 10}


async def test_a_defensive_list_is_held_while_the_filter_is_off(market) -> None:
    repo, _report = market
    changes = {"universe": "tech", "hold_sessions": 5}
    cash = spec_of(**changes, market_filter=TIMING)
    defended = spec_of(**changes, market_filter={**TIMING, "otherwise": DEFENCE})
    plain = (await StrategyBacktest(repo).run(cash)).result
    result = (await StrategyBacktest(repo).run(defended)).result
    assert result.market_timing.cash_share == 0 < plain.market_timing.cash_share
    assert result.market_timing.exits == plain.market_timing.exits
    assert len(result.latest_defensive_picks) == 10
    assert all(int(p.symbol[:4]) % 2 == 1 for p in result.latest_defensive_picks)
    assert all(int(p.symbol[:4]) % 2 == 0 for p in result.latest_picks)
    fall = next(p for p in result.phases if p.direction == "down")
    assert fall.strategy_return_pct < 0  # still invested while the market falls
    held = {h.horizon: h.raw_return_pct for h in result.horizons}
    assert held != {h.horizon: h.raw_return_pct for h in plain.horizons}
    assert any("防守名單" in note for note in result.notes)


def test_the_defensive_list_is_checked_fingerprinted_and_shown() -> None:
    rule = {**TIMING, "otherwise": {**DEFENCE, "filters": [{"key": "volatility_60d", "max": 30}]}}
    spec = spec_of(market_filter=rule)
    assert spec.fingerprint() != spec_of(market_filter=TIMING).fingerprint()
    assert spec_of(**spec.canonical()) == spec
    assert "volatility_60d" in spec_keys(spec)
    shown = spec_out(spec).market_filter.otherwise
    assert (shown.universe, shown.sort_label, shown.filters[0].label) == (
        "non_tech",
        "綜合評分",
        "60 日波動率",
    )


@pytest.mark.parametrize(
    ("otherwise", "message"),
    [
        ("cash", "otherwise 必須是物件"),
        ({}, "otherwise：缺少 sort"),
        ({"sort": "no_such_metric"}, "otherwise：sort 不在"),
        ({**DEFENCE, "top_n": 2}, "otherwise：top_n"),
        ({**DEFENCE, "universe": "banks"}, "otherwise：universe"),
        ({**DEFENCE, "hold_sessions": 5}, "otherwise：不認得的欄位"),
    ],
)
def test_an_invalid_defensive_list_is_refused(otherwise, message) -> None:
    spec, errors = parse_spec({**GOOD_SPEC, "market_filter": {**TIMING, "otherwise": otherwise}})
    assert spec is None
    assert any(message in error for error in errors), errors


def test_the_new_fields_are_part_of_the_fingerprint_only_when_used() -> None:
    plain = spec_of()
    assert spec_of(universe="all").fingerprint() == plain.fingerprint()
    assert "universe" not in plain.canonical() and "market_filter" not in plain.canonical()
    prints = {
        spec.fingerprint()
        for spec in (
            plain,
            spec_of(universe="tech"),
            spec_of(universe="non_tech"),
            spec_of(market_filter=TIMING),
            spec_of(market_filter={**TIMING, "confirm": 2}),
        )
    }
    assert len(prints) == 5
    shown = spec_out(spec_of(universe="tech", market_filter={"kind": "index_above_ma"}))
    assert (shown.universe, shown.market_filter.window, shown.market_filter.confirm) == (
        "tech",
        60,
        3,
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"universe": "banks"}, "universe 只能是"),
        ({"universe": 1}, "universe 只能是"),
        ({"market_filter": "ma60"}, "market_filter 必須是物件"),
        ({"market_filter": {"kind": "rsi"}}, "kind 只能是"),
        ({"market_filter": {**TIMING, "window": 5}}, "window"),
        ({"market_filter": {**TIMING, "window": 60.5}}, "window"),
        ({"market_filter": {**TIMING, "confirm": True}}, "confirm"),
        ({"market_filter": {**TIMING, "confirm": 11}}, "confirm"),
        ({"market_filter": {**TIMING, "else": {}}}, "不認得的欄位：else"),
    ],
)
def test_invalid_values_are_refused_in_chinese(changes, message) -> None:
    spec, errors = parse_spec({**GOOD_SPEC, **changes})
    assert spec is None
    assert any(message in error for error in errors), errors


async def test_a_stored_run_from_before_these_fields_still_loads(market) -> None:
    repo, _report = market
    me = user(uuid4())
    lab = StrategyLab(repo)
    run = await lab.submit(me.id, GOOD_SPEC)
    old = (await StrategyBacktest(repo).run(spec_of())).result.model_dump(mode="json")
    for key in ("phases", "market_weighting", "market_timing", "offsets"):
        del old[key]
    loaded = StrategyResult.model_validate(old)
    assert loaded.phases == [] and loaded.market_timing is None
    assert run.spec.universe == "all" and run.spec.market_filter is None
