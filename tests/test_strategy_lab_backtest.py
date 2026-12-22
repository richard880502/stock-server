"""The strategy backtest against the factor study: the same rules give the same numbers."""

from __future__ import annotations

import time
from datetime import date, timedelta

import numpy as np
import pytest
from strategy_lab_support import DAYS, GOOD_SPEC, series, studied_market, weekdays

from quant_signal.application import factor_study as study_module
from quant_signal.application.strategy_lab import (
    PanelUnavailable,
    StrategyBacktest,
    measure_day,
    panel_state,
    parse_spec,
)
from quant_signal.quant import factor_study as maths
from quant_signal.quant.strategy_panel import PanelRow


@pytest.fixture(autouse=True)
def short_curves(monkeypatch):
    """130 sessions give about four holding periods: let curves show from three."""
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )


def spec_of(**changes):
    spec, errors = parse_spec({**GOOD_SPEC, **changes})
    assert errors == [] and spec is not None
    return spec


async def test_the_same_rules_as_a_preset_give_the_same_numbers_as_the_study() -> None:
    repo, report = await studied_market()
    started = time.monotonic()
    outcome = await StrategyBacktest(repo).run(spec_of())
    seconds = time.monotonic() - started
    print(f"one strategy backtest on the synthetic market: {seconds:.2f}s")  # noqa: T201
    result = outcome.result
    assert outcome.batch == report.id
    # The composite score starts three sample dates into this market, so the test does too.
    assert result.history_dates == report.params.sample_dates == 26
    assert result.sample_dates == 23
    assert [(item.key, item.first_day) for item in result.limited_by] == [
        ("composite", report.history["composite"])
    ]
    assert (result.first_day, result.last_day) == (
        report.history["composite"],
        report.params.last_day,
    )

    preset = {p.horizon: p for p in report.presets if p.key == "balanced"}
    assert preset  # the study measured the preset
    assert {h.horizon for h in result.horizons} == set(preset)
    for horizon in result.horizons:
        record = preset[horizon.horizon]
        assert horizon.dates == record.dates
        for field in (
            "avg_count",
            "raw_return_pct",
            "excess_pct",
            "median_excess_pct",
            "win_share",
            "worst_excess_pct",
            "down_market_dates",
            "excess_down_market_pct",
            "raw_down_market_pct",
        ):
            assert getattr(horizon, field) == getattr(record, field), field
        # A test that starts late is split into its own two halves, not the study's.
        assert horizon.excess_early_pct is not None

    # Held 20 sessions, the list can change hands on any of four weeks: the curve is their
    # average, over the sessions all four were running.
    curve = result.curve
    assert curve is not None and curve.key == "strategy"
    assert curve.hold_sessions == 20 and curve.top_n == 20
    assert [item.offset for item in result.offsets] == [0, 1, 2, 3]
    for field in ("total_return_pct", "benchmark_return_pct", "excess_return_pct"):
        values = [getattr(item, field) for item in result.offsets]
        assert getattr(curve, field) == pytest.approx(np.mean(values), abs=1e-3), field
    assert curve.max_drawdown_pct == pytest.approx(
        np.mean([item.max_drawdown_pct for item in result.offsets]), abs=1e-3
    )
    assert curve.points[0].day == max(item.first_trade for item in result.offsets)

    assert result.dates_with_picks <= result.sample_dates
    assert result.avg_picks <= 20
    assert len(result.latest_picks) == 20
    assert result.latest_picks[0].symbol.endswith((".TW", ".TWO"))
    assert outcome.verdict.level in {"pass", "weak", "fail", "insufficient"}


async def test_sessions_published_after_the_study_do_not_change_the_result() -> None:
    repo, report = await studied_market()
    before = await StrategyBacktest(repo).run(spec_of())
    later = weekdays(DAYS[-1] + timedelta(days=14), 8)  # eight sessions after the last sample
    assert later[0] > report.as_of
    rows = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        rows += series(f"{1000 + n}{suffix}", later, [0.03 * (1 if n % 2 else -1)] * len(later))
    await repo.upsert_market_stock_days(rows)
    after = await StrategyBacktest(repo).run(spec_of())
    assert after.result == before.result
    assert after.verdict == before.verdict


async def test_a_longer_hold_and_fewer_names_change_the_curve_only() -> None:
    repo, report = await studied_market()
    base = (await StrategyBacktest(repo).run(spec_of())).result
    other = (await StrategyBacktest(repo).run(spec_of(top_n=10, hold_sessions=5))).result
    assert [h.horizon for h in base.horizons] == [h.horizon for h in other.horizons]
    assert all(h.avg_count == 10 for h in other.horizons)
    assert other.curve is not None and other.curve.hold_sessions == 5 and other.curve.top_n == 10
    assert other.curve.rebalances > base.curve.rebalances  # type: ignore[union-attr]


def _row(symbol: str, composite: float | None, aligned: bool | None, flags=()) -> PanelRow:
    metrics: dict[str, object] = {"avg_turnover_20d": 5e8}
    if aligned is not None:
        metrics["trend_aligned"] = aligned
    return PanelRow(
        symbol=symbol,
        name=f"名{symbol}",
        market="TW",
        close=10.0,
        metrics=metrics,
        flags=tuple(flags),
        scores={},
        composite=composite,
    )


def test_a_false_condition_needs_a_stored_false_and_an_unrankable_stock_is_not_a_pick() -> None:
    rows = [
        _row("A.TW", 90, False),
        _row("B.TW", 80, True),
        _row("C.TW", 70, None),  # the flag is unknown: not "false"
        _row("D.TW", None, False),  # nothing to sort by: never fills the list
        _row("E.TW", 60, False, flags=("disposition",)),  # risk-flagged: excluded
        _row("F.TW", 50, False),
    ]
    forwards = {row.symbol: np.full((1, 3), 0.01) for row in rows}
    spec = spec_of(filters=[{"key": "trend_aligned", "equals": False}], top_n=5)
    measured = measure_day(date(2027, 1, 4), rows, 0, forwards, spec)
    assert [symbol for symbol, _ in measured.picks] == ["A.TW", "F.TW"]
    # the universe is the liquid, unflagged names, whatever the strategy picked
    assert set(measured.universe) == {"A.TW", "B.TW", "C.TW", "D.TW", "F.TW"}
    # "flag is true" works the way the screener's own preset conditions do
    true_spec = spec_of(filters=[{"key": "trend_aligned", "equals": True}], top_n=5)
    assert [s for s, _ in measure_day(date(2027, 1, 4), rows, 0, forwards, true_spec).picks] == [
        "B.TW"
    ]
    # fewer than MIN_PICKS names is no measurement
    assert measured.pick_days[20] is None


async def test_rules_nothing_satisfies_give_an_empty_but_valid_result() -> None:
    repo, _ = await studied_market()
    result = (
        await StrategyBacktest(repo).run(spec_of(filters=[{"key": "ret_20d", "min": 900}]))
    ).result
    assert result.dates_with_picks == 0 and result.avg_picks == 0
    assert result.latest_picks == [] and result.curve is None and result.horizons == []


async def test_the_verdict_uses_the_tried_count_and_the_hold_horizon() -> None:
    repo, _ = await studied_market()
    fresh = await StrategyBacktest(repo).run(spec_of(), tried_before=0)
    many = await StrategyBacktest(repo).run(spec_of(), tried_before=12)
    assert fresh.result == many.result
    assert fresh.verdict.caveats != many.verdict.caveats


async def test_no_panel_means_no_backtest() -> None:
    from strategy_lab_support import ranked_market

    repo = await ranked_market()
    assert (await panel_state(repo)).available is False
    with pytest.raises(PanelUnavailable):
        await StrategyBacktest(repo).run(spec_of())


async def test_a_panel_pruned_midway_is_a_plain_failure() -> None:
    repo, report = await studied_market()
    days = await repo.panel_days(report.id)
    del repo.panel_store[(report.id, days[3])]
    assert (await panel_state(repo)).available is False
    with pytest.raises(PanelUnavailable):
        await StrategyBacktest(repo).run(spec_of())


async def test_the_horizons_follow_maths_horizons() -> None:
    repo, _ = await studied_market()
    result = (await StrategyBacktest(repo).run(spec_of())).result
    assert [h.horizon for h in result.horizons] == [
        h for h in maths.HORIZONS if h in {x.horizon for x in result.horizons}
    ]
