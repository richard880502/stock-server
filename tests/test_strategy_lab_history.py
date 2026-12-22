"""How far back each metric goes: the study records it; the lab validates, tests and explains
with it. Also the price cache that lets consecutive backtests share one read of the market.

The synthetic market has 26 sample dates. Price metrics that need 20 sessions exist on all of
them, the composite score from the fourth, 120-session metrics from the sixteenth, and anything
that needs fundamentals (the P/E ratio) never.
"""

from __future__ import annotations

import asyncio
import json
import zlib
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from strategy_lab_support import GOOD_SPEC, ME, NOW, FakeLLM, studied_market

from quant_signal.application import factor_study as study_module
from quant_signal.application.factor_study import study_due
from quant_signal.application.strategy_lab import (
    WARMUP_DAYS,
    LabInvalid,
    MarketCache,
    StrategyBacktest,
    StrategyLab,
    lab_catalogue,
    load_market,
    parse_spec,
    run_next_strategy,
    warm_market,
)
from quant_signal.quant.strategy_panel import decode_day

LIQUID = {"key": "avg_turnover_20d", "min": 20_000_000}
WITH_PE = {**GOOD_SPEC, "filters": [LIQUID, {"key": "pe_ratio", "max": 15}]}
LATE = {**GOOD_SPEC, "sort": "ret_120d", "hold_sessions": 5}  # eleven sample dates
HOLD_MINIMUM = {"5": 7, "20": 22, "60": 62}


@pytest.fixture(autouse=True)
def short_curves(monkeypatch):
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )


@pytest.fixture
async def market():
    repo, report = await studied_market()
    return repo, report, await repo.panel_days(report.id)


def lab(repo, llm=None) -> StrategyLab:
    return StrategyLab(repo, client=llm, llm_enabled=True, clock=lambda: NOW)


def label(key: str) -> str:
    return next(entry.label for entry in lab_catalogue() if entry.key == key)


def spec_of(raw):
    spec, errors = parse_spec(raw)
    assert errors == [] and spec is not None
    return spec


def forget_history(repo, report) -> None:
    """The stored report as one computed before the history was recorded."""
    repo.factor_studies[report.id] = report.model_copy(update={"history": None})


# ------------------------------------------------------------------ the study


async def test_the_study_records_the_first_date_each_metric_has_data_on(market) -> None:
    repo, report, days = market
    assert len(days) == 26
    assert report.history is not None
    assert report.history["ret_5d"] == report.history["avg_turnover_20d"] == days[0]
    assert report.history["composite"] == report.history["ret_60d"] == days[3]
    assert report.history["ret_120d"] == report.history["trend_aligned"] == days[15]
    assert "pe_ratio" not in report.history and "market_cap" not in report.history
    assert set(report.history) <= {entry.key for entry in lab_catalogue()}


async def test_a_report_without_the_history_makes_the_study_due_once(market) -> None:
    repo, report, _days = market
    assert await study_due(repo) is False
    forget_history(repo, report)
    assert await study_due(repo) is True


# ------------------------------------------------------------------ meta and the prompt


async def test_meta_says_how_far_back_each_metric_goes(market) -> None:
    repo, _report, days = market
    meta = await lab(repo).meta()
    found = {m.key: (m.history_from, m.history_dates) for m in meta.metrics}
    assert found["ret_5d"] == (days[0], 26)
    assert found["composite"] == (days[3], 23)
    assert found["ret_120d"] == (days[15], 11)
    assert found["pe_ratio"] == (None, 0)
    assert meta.min_history_dates == HOLD_MINIMUM


async def test_the_model_is_told_the_history_and_gets_one_chance_to_drop_a_metric_without_any(
    market,
) -> None:
    repo, _report, _days = market
    llm = FakeLLM(WITH_PE, GOOD_SPEC)
    run = await lab(repo, llm).propose(ME, "便宜的好股票")
    assert run.status == "queued" and run.attempts == 2

    first, second = (payload for _prompt, payload in llm.calls)
    assert first["sample_dates"] == 26
    assert first["limits"]["min_history_dates"] == HOLD_MINIMUM
    told = {item["key"]: item["history_dates"] for item in first["metrics"]}
    assert (told["ret_5d"], told["composite"], told["ret_120d"], told["pe_ratio"]) == (
        26,
        23,
        11,
        0,
    )
    assert "problems" not in first
    assert second["problems"] == [
        f"「{label('pe_ratio')}」（pe_ratio）目前還沒有累積足夠的歷史資料，不能用來回測，請改用其他指標"
    ]
    assert second["previous_attempt"]["filters"] == WITH_PE["filters"]


async def test_a_proposal_the_history_still_cannot_test_is_stored_as_rejected(market) -> None:
    repo, _report, _days = market
    run = await lab(repo, FakeLLM(WITH_PE)).propose(ME, "便宜的好股票")
    assert run.status == "rejected" and run.attempts == 2 and run.spec is None
    assert len(run.errors) == 1 and "pe_ratio" in run.errors[0]


async def test_rules_the_history_cannot_test_are_refused_with_what_to_change(market) -> None:
    repo, _report, days = market
    with pytest.raises(LabInvalid) as too_long:
        await lab(repo).submit(ME, {**GOOD_SPEC, "hold_sessions": 60})
    assert too_long.value.errors == [
        f"「{label('composite')}」（composite）從 {days[3].isoformat()} 才有資料，"
        "只有 23 個取樣日；持有 60 個交易日至少需要 62 個取樣日才能判斷，"
        "請把持有天數改成 5 或 20，或改用歷史較長的指標"
    ]
    with pytest.raises(LabInvalid) as later:
        await lab(repo).submit(ME, {**LATE, "hold_sessions": 20})
    assert "只有 11 個取樣日" in later.value.errors[0]
    assert "請把持有天數改成 5，或改用歷史較長的指標" in later.value.errors[0]
    with pytest.raises(LabInvalid) as none:
        await lab(repo).submit(ME, WITH_PE)
    assert "目前還沒有累積足夠的歷史資料" in none.value.errors[0]
    assert repo.strategy_runs == {}


async def test_a_history_recorded_before_this_is_unknown_and_nothing_is_refused(market) -> None:
    repo, report, _days = market
    forget_history(repo, report)
    meta = await lab(repo).meta()
    assert all(m.history_from is None and m.history_dates is None for m in meta.metrics)

    llm = FakeLLM(WITH_PE)
    run = await lab(repo, llm).propose(ME, "便宜的好股票")
    assert run.status == "queued" and run.attempts == 1
    payload = llm.calls[0][1]
    assert "sample_dates" not in payload and "min_history_dates" not in payload["limits"]
    assert all("history_dates" not in item for item in payload["metrics"])

    assert await run_next_strategy(repo, clock=lambda: NOW) is True
    done = await lab(repo).get(ME, run.id)
    assert done.status == "done" and done.verdict.level == "insufficient"
    assert done.result.sample_dates == done.result.history_dates == 26
    assert done.result.limited_by == []


# ------------------------------------------------------------------ the backtest


async def test_a_metric_that_starts_late_shortens_the_test_and_the_result_says_so(market) -> None:
    repo, _report, days = market
    outcome = await StrategyBacktest(repo).run(spec_of(LATE))
    result = outcome.result
    assert (result.sample_dates, result.history_dates) == (11, 26)
    assert (result.first_day, result.last_day) == (days[15], days[-1])
    assert [(item.key, item.label, item.first_day) for item in result.limited_by] == [
        ("ret_120d", label("ret_120d"), days[15])
    ]
    assert result.dates_with_picks == 11  # every date of the test, not 11 of 26
    picks = next(check for check in outcome.verdict.checks if check.code == "enough_picks")
    assert picks.ok and "11 個取樣日中有 11 個" in picks.text
    history = next(check for check in outcome.verdict.checks if check.code == "enough_history")
    assert not history.ok
    assert history.text.startswith(
        f"「{label('ret_120d')}」從 {days[15].isoformat()} 才有資料，"
        "所以只回測了之後的 11 個取樣日（全部歷史有 26 個），不到半年"
    )
    assert outcome.verdict.level != "pass"


@pytest.mark.parametrize("raw", [GOOD_SPEC, LATE, {**GOOD_SPEC, "hold_sessions": 5}])
async def test_starting_late_changes_no_measured_number(market, raw) -> None:
    """The dates before a metric exists never held a list: leaving them out must give the
    numbers the whole history gives (only the two halves are split differently)."""
    repo, report, _days = market
    windowed = (await StrategyBacktest(repo).run(spec_of(raw))).result
    forget_history(repo, report)
    whole = (await StrategyBacktest(repo).run(spec_of(raw))).result
    assert windowed.limited_by and not whole.limited_by
    assert windowed.sample_dates < whole.sample_dates == windowed.history_dates

    halves = {"excess_early_pct", "excess_late_pct"}
    assert [h.model_dump(exclude=halves) for h in windowed.horizons] == [
        h.model_dump(exclude=halves) for h in whole.horizons
    ]
    assert windowed.curve == whole.curve and windowed.curve is not None
    assert windowed.latest_picks == whole.latest_picks
    assert windowed.dates_with_picks == whole.dates_with_picks


async def test_a_queued_run_whose_metric_lost_its_history_fails_with_a_plain_reason(market) -> None:
    repo, report, _days = market
    run = await lab(repo).submit(ME, GOOD_SPEC)
    kept = {key: day for key, day in report.history.items() if key != "composite"}
    repo.factor_studies[report.id] = report.model_copy(update={"history": kept})
    assert await run_next_strategy(repo, clock=lambda: NOW + timedelta(minutes=1)) is True
    failed = await lab(repo).get(ME, run.id)
    assert failed.status == "failed"
    assert failed.error == f"這個策略用到的「{label('composite')}」目前沒有歷史資料，無法回測"


# ------------------------------------------------------------------ the price cache


def counting(repo, name: str) -> list[object]:
    """Wrap one repository method and list every call's first argument."""
    calls: list[object] = []
    original = getattr(repo, name)

    def wrapper(*args, **kwargs):
        calls.append(args[-1] if args else None)
        return original(*args, **kwargs)

    setattr(repo, name, wrapper)
    return calls


async def test_the_prices_are_read_once_for_a_history_and_the_result_is_the_same(market) -> None:
    repo, _report, _days = market
    plain = await StrategyBacktest(repo).run(spec_of(GOOD_SPEC))
    reads = counting(repo, "iter_market_histories")
    cache = MarketCache()
    first = await StrategyBacktest(repo, cache=cache).run(spec_of(GOOD_SPEC))
    second = await StrategyBacktest(repo, cache=cache).run(spec_of(GOOD_SPEC))
    other = await StrategyBacktest(repo, cache=cache).run(spec_of(LATE))
    assert len(reads) == 1
    assert first.result == second.result == plain.result
    assert first.verdict == second.verdict == plain.verdict
    assert other.result == (await StrategyBacktest(repo).run(spec_of(LATE))).result


async def test_dates_before_the_test_are_read_only_until_their_universe_is_known(market) -> None:
    repo, _report, days = market
    cache = MarketCache()
    loads = counting(repo, "load_panel_day")
    await StrategyBacktest(repo, cache=cache).run(spec_of(LATE))
    assert loads == days  # the first run needs every date's universe for the benchmark
    loads.clear()
    await StrategyBacktest(repo, cache=cache).run(spec_of(LATE))
    assert loads == days[15:]  # afterwards only the dates the strategy is tested on


async def test_warming_loads_the_current_history_once_and_a_new_study_replaces_it(market) -> None:
    repo, report, _days = market
    cache = MarketCache()
    reads = counting(repo, "iter_market_histories")
    assert await warm_market(repo, cache) is True
    assert await warm_market(repo, cache) is False
    assert cache.get(report.id) is not None and len(reads) == 1
    await StrategyBacktest(repo, cache=cache).run(spec_of(GOOD_SPEC))
    assert len(reads) == 1  # the backtest used what the warm-up read

    newer = report.model_copy(
        update={"id": uuid4(), "computed_at": report.computed_at + timedelta(1)}
    )
    for day in await repo.panel_days(report.id):
        payload = await repo.load_panel_day(report.id, day)
        await repo.save_panel_day(newer.id, newer.version, day, payload, 60, newer.computed_at)
    await repo.save_factor_study(newer)
    assert await warm_market(repo, cache) is True
    assert cache.get(report.id) is None and cache.get(newer.id) is not None


async def test_nothing_is_warmed_while_no_history_is_available() -> None:
    from strategy_lab_support import ranked_market

    repo = await ranked_market()
    assert await warm_market(repo, MarketCache()) is False


# ------------------------------------------------------------------ the worker's loops


async def test_the_two_queues_run_side_by_side_and_the_idle_strategy_loop_warms_once(
    monkeypatch,
) -> None:
    from quant_signal.workers import backtests as worker

    calls: list[str] = []

    async def single() -> bool:
        calls.append("single")
        return False

    async def strategy() -> bool:
        calls.append("strategy")
        return False

    async def warm() -> None:
        calls.append("warm")

    monkeypatch.setattr(worker, "process_once", single)
    monkeypatch.setattr(worker, "process_strategy_once", strategy)
    monkeypatch.setattr(worker, "warm_strategy_market", warm)
    monkeypatch.setattr(
        worker, "get_settings", lambda: SimpleNamespace(backtest_poll_seconds=0.005)
    )
    task = asyncio.create_task(worker.run_backtests_forever())
    await asyncio.sleep(0.06)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls.count("single") >= 2 and calls.count("strategy") >= 2
    assert calls.count("warm") == 1  # not again before WARM_EVERY_SECONDS have passed


async def test_a_busy_strategy_queue_does_not_hold_up_single_backtests(monkeypatch) -> None:
    from quant_signal.workers import backtests as worker

    done: list[str] = []
    release = asyncio.Event()

    async def single() -> bool:
        done.append("single")
        return False

    async def strategy() -> bool:
        await release.wait()  # a long strategy run
        return False

    async def warm() -> None:
        return None

    monkeypatch.setattr(worker, "process_once", single)
    monkeypatch.setattr(worker, "process_strategy_once", strategy)
    monkeypatch.setattr(worker, "warm_strategy_market", warm)
    monkeypatch.setattr(
        worker, "get_settings", lambda: SimpleNamespace(backtest_poll_seconds=0.005)
    )
    task = asyncio.create_task(worker.run_backtests_forever())
    await asyncio.sleep(0.05)
    assert len(done) >= 2  # single-symbol backtests kept going meanwhile
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_an_error_in_one_queue_is_logged_and_neither_loop_stops(monkeypatch, caplog) -> None:
    from quant_signal.workers import backtests as worker

    calls: list[str] = []

    async def single() -> bool:
        calls.append("single")
        if calls.count("single") == 1:
            raise RuntimeError("database went away")
        return False

    async def strategy() -> bool:
        calls.append("strategy")
        if calls.count("strategy") == 2:
            raise RuntimeError("database went away")
        return False

    async def warm() -> None:
        return None

    monkeypatch.setattr(worker, "process_once", single)
    monkeypatch.setattr(worker, "process_strategy_once", strategy)
    monkeypatch.setattr(worker, "warm_strategy_market", warm)
    monkeypatch.setattr(
        worker, "get_settings", lambda: SimpleNamespace(backtest_poll_seconds=0.005)
    )
    with caplog.at_level("ERROR"):
        task = asyncio.create_task(worker.run_backtests_forever())
        await asyncio.sleep(0.08)
        assert not task.done()  # neither failure ended the worker
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls.count("single") >= 3 and calls.count("strategy") >= 4
    messages = [record.getMessage() for record in caplog.records]
    assert any("single-symbol backtest queue" in text for text in messages)
    assert any("strategy lab queue" in text for text in messages)


# ------------------------------------------------------------------ the stored snapshot


def test_a_stored_row_is_read_as_written_and_a_row_of_the_wrong_shape_is_corrupt() -> None:
    def packed(metrics: object) -> bytes:
        document = {"format": 1, "rows": [["2330.TW", "台積電", "TW", 10.5, metrics, [], {}, 55]]}
        return zlib.compress(json.dumps(document).encode())

    (row,) = decode_day(packed({"ret_5d": 1.5, "trend_aligned": False, "sessions": 300}))
    assert row.metrics == {"ret_5d": 1.5, "trend_aligned": False, "sessions": 300}
    assert row.composite == 55.0 and isinstance(row.composite, float)
    with pytest.raises(ValueError, match="corrupt panel data"):
        decode_day(packed([1, 2, 3]))


async def test_the_prices_are_loaded_from_shortly_before_the_first_sample_date() -> None:
    """Only the sessions that warm up the market's moving average are read before the study's
    first sample date: the stored history can be several times longer than the study."""
    repo, report = await studied_market()
    days = await repo.panel_days(report.id)
    reads = counting(repo, "iter_market_histories")
    market = await load_market(repo, report, days)
    assert min(days) - timedelta(days=WARMUP_DAYS) <= market.sessions[0] <= min(days)
    assert market.sessions[-1] == report.as_of
    assert reads == [len(market.sessions)]
    assert all(len(values) == len(market.sessions) for values in market.daily.values())
