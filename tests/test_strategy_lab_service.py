"""The strategy lab service and the worker's part, on the in-memory repository."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from strategy_lab_support import GOOD_SPEC, ME, NOW, YOU, FakeLLM, ranked_market, studied_market

from quant_signal.application import factor_study as study_module
from quant_signal.application.llm_analysis import LLMProviderError
from quant_signal.application.strategy_lab import (
    FAILED_UNEXPECTED,
    MAX_ACTIVE_RUNS,
    MAX_ERRORS,
    MAX_RUNS_PER_DAY,
    STALE_AFTER,
    LabInvalid,
    LabLimit,
    LabNotConfigured,
    LabNotFound,
    LabUnavailable,
    StrategyLab,
    lab_catalogue,
    run_next_strategy,
)
from quant_signal.quant.strategy_prompt import MAX_GOAL


@pytest.fixture(autouse=True)
def short_curves(monkeypatch):
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )


@pytest.fixture
async def market():
    repo, report = await studied_market()
    return repo, report


def lab(repo, llm=None, *, enabled=True, clock=None) -> StrategyLab:
    return StrategyLab(repo, client=llm, llm_enabled=enabled, clock=clock or (lambda: NOW))


BAD = {**GOOD_SPEC, "sort": "no_such_metric", "top_n": 3}


async def test_meta_lists_the_catalogue_limits_and_the_panel(market) -> None:
    repo, report = market
    meta = await lab(repo, FakeLLM(GOOD_SPEC)).meta()
    assert meta.llm_enabled and meta.panel.available
    assert meta.panel.as_of == report.as_of and meta.panel.sample_dates == 26
    keys = {m.key for m in meta.metrics}
    assert {"composite", "momentum", "avg_turnover_20d", "ret_20d"} <= keys
    assert (meta.hold_choices, meta.top_min, meta.top_max) == ([5, 20, 60], 5, 50)
    assert meta.max_filters == 8 and meta.max_goal == MAX_GOAL and meta.notes
    off = await lab(await ranked_market(), enabled=False).meta()
    assert not off.llm_enabled and not off.panel.available and off.panel.as_of is None


async def test_a_valid_proposal_is_queued_with_the_model_and_the_raw_proposal(market) -> None:
    repo, _ = market
    llm = FakeLLM(GOOD_SPEC)
    run = await lab(repo, llm).propose(ME, "  找流動性好、綜合分數高的股票\n")
    assert run.status == "queued" and run.source == "ai" and run.attempts == 1
    assert run.goal == "找流動性好、綜合分數高的股票" and run.model == "fake-strategist"
    assert run.proposal == GOOD_SPEC and run.errors == []
    assert run.spec is not None and run.spec.sort_label == "多因子參考分"
    assert (run.spec.filters[0].label, run.spec.filters[0].unit) == ("20 日均成交值", "元")
    assert run.result is None and run.verdict is None and run.tried_before == 0
    assert len(llm.calls) == 1 and llm.calls[0][1]["goal"] == run.goal
    assert (await lab(repo).get(ME, run.id)).id == run.id


async def test_an_invalid_proposal_is_fed_back_once_and_then_accepted(market) -> None:
    repo, _ = market
    llm = FakeLLM(BAD, GOOD_SPEC)
    run = await lab(repo, llm).propose(ME, "高分股")
    assert run.status == "queued" and run.attempts == 2 and run.proposal == GOOD_SPEC
    second = llm.calls[1][1]
    assert second["previous_attempt"] == BAD and second["problems"]
    assert any("no_such_metric" in problem for problem in second["problems"])


async def test_two_invalid_proposals_are_stored_as_rejected_and_run_nothing(market) -> None:
    repo, _ = market
    llm = FakeLLM(BAD, {**BAD, "top_n": 1})
    run = await lab(repo, llm).propose(ME, "高分股")
    assert run.status == "rejected" and run.attempts == 2 and run.spec is None
    assert run.errors and run.proposal == {**BAD, "top_n": 1}
    assert run.model == "fake-strategist" and run.result is None
    assert [r.status for r in repo.strategy_runs.values()] == ["rejected"]
    assert await run_next_strategy(repo, clock=lambda: NOW) is False  # nothing to claim


async def test_the_model_off_is_503_and_a_missing_panel_is_409_before_any_model_call() -> None:
    repo = await ranked_market()
    llm = FakeLLM(GOOD_SPEC)
    with pytest.raises(LabNotConfigured):
        await lab(repo, llm, enabled=False).propose(ME, "高分股")
    with pytest.raises(LabUnavailable) as caught:
        await lab(repo, llm).propose(ME, "高分股")
    assert "歷史資料" in str(caught.value)
    assert llm.calls == [] and repo.strategy_runs == {}
    with pytest.raises(LabUnavailable):
        await lab(repo).submit(ME, GOOD_SPEC)


async def test_a_model_failure_stores_nothing_and_surfaces(market) -> None:
    repo, _ = market
    with pytest.raises(LLMProviderError):
        await lab(repo, FakeLLM(LLMProviderError("timeout"))).propose(ME, "高分股")
    with pytest.raises(LLMProviderError):  # also on the correction round
        await lab(repo, FakeLLM(BAD, LLMProviderError("timeout"))).propose(ME, "高分股")
    assert repo.strategy_runs == {}


async def test_an_empty_goal_is_422(market) -> None:
    repo, _ = market
    llm = FakeLLM(GOOD_SPEC)
    with pytest.raises(LabInvalid):
        await lab(repo, llm).propose(ME, " \n\t ")
    assert llm.calls == []


async def test_a_manual_strategy_is_validated_and_queued_without_the_model(market) -> None:
    repo, _ = market
    with pytest.raises(LabInvalid) as caught:
        await lab(repo).submit(ME, {**GOOD_SPEC, "top_n": 2, "colour": 1})
    assert len(caught.value.errors) == 2 and repo.strategy_runs == {}
    run = await lab(repo).submit(ME, GOOD_SPEC)
    assert run.status == "queued" and run.source == "manual" and run.goal == ""
    assert run.model is None and run.attempts == 0 and run.proposal is None


async def test_text_and_numbers_postgres_cannot_store_are_cleaned_first(market) -> None:
    repo, _ = market
    run = await lab(repo).submit(ME, {**GOOD_SPEC, "name": "高\x00綜合分"})
    assert run.spec is not None and run.spec.name == "高綜合分"

    odd = {**BAD, "note\x00": float("nan"), "filters": [{"key": "ret_20d", "min": float("inf")}]}
    rejected = await lab(repo, FakeLLM(odd)).propose(YOU, "高分股")
    assert rejected.status == "rejected" and rejected.proposal is not None
    assert rejected.proposal["note"] is None
    assert rejected.proposal["filters"] == [{"key": "ret_20d", "min": None}]
    assert all("\x00" not in line for line in rejected.errors)


async def test_an_oversized_or_absurd_manual_strategy_is_refused_briefly(market) -> None:
    repo, _ = market
    with pytest.raises(LabInvalid) as caught:
        await lab(repo).submit(ME, {**GOOD_SPEC, **{f"junk{n}": n for n in range(2000)}})
    assert caught.value.errors == ["策略內容太長：請減少條件或縮短說明"]
    with pytest.raises(LabInvalid) as caught:
        await lab(repo).submit(ME, {**GOOD_SPEC, **{f"j{n}": n for n in range(40)}})
    assert len(caught.value.errors) == MAX_ERRORS
    with pytest.raises(LabInvalid):  # an integer no float can hold
        await lab(repo).submit(
            ME, {**GOOD_SPEC, "filters": [{"key": "avg_turnover_20d", "min": 10**400}]}
        )
    assert repo.strategy_runs == {}


async def test_the_same_rules_are_returned_from_the_finished_run_not_run_again(market) -> None:
    repo, report = market
    first = await lab(repo).submit(ME, GOOD_SPEC)
    # while it waits or runs, the same rules are the same job: a second click adds nothing
    again = await lab(repo).submit(ME, {**GOOD_SPEC, "name": "換個名字"})
    assert again.id == first.id
    repo.strategy_runs[first.id].status = "running"
    assert (await lab(repo).submit(ME, GOOD_SPEC)).id == first.id
    repo.strategy_runs[first.id].status = "queued"
    assert (await lab(repo).submit(YOU, GOOD_SPEC)).id != first.id  # not another user's
    assert await run_next_strategy(repo, clock=lambda: NOW) is True
    assert await run_next_strategy(repo, clock=lambda: NOW) is True
    done = await lab(repo).get(ME, first.id)
    assert done.status == "done" and done.result is not None and done.verdict is not None
    same = await lab(repo).submit(ME, {**GOOD_SPEC, "name": "又換一個", "rationale": "x"})
    assert same.id == first.id and same.status == "done"
    assert len(repo.strategy_runs) == 2
    # another user does not share it; different rules are a new run
    assert (await lab(repo).submit(YOU, GOOD_SPEC)).id != first.id
    changed = await lab(repo).submit(ME, {**GOOD_SPEC, "top_n": 25})
    assert changed.status == "queued" and changed.id != first.id
    # a result computed on an older batch is not reused
    repo.strategy_runs[first.id].panel_batch = uuid4()
    fresh = await lab(repo).submit(ME, GOOD_SPEC)
    assert fresh.id != first.id
    assert report.id  # the batch the reusable result must match


async def test_tried_before_counts_the_users_distinct_strategies(market) -> None:
    repo, _ = market
    one = await lab(repo).submit(ME, GOOD_SPEC)
    two = await lab(repo).submit(ME, {**GOOD_SPEC, "top_n": 10})
    repo.strategy_runs[one.id].status = "failed"  # sent again after a failure
    same_as_one = await lab(repo).submit(ME, {**GOOD_SPEC, "name": "同條件"})
    assert (one.tried_before, two.tried_before) == (0, 1)
    assert same_as_one.tried_before == 2  # two distinct strategies were already there
    other_user = await lab(repo).submit(YOU, GOOD_SPEC)
    assert other_user.tried_before == 0


async def test_at_most_three_runs_wait_or_run_at_once(market) -> None:
    repo, _ = market
    ticks = iter(range(100))
    clock = lambda: NOW + timedelta(seconds=next(ticks))  # noqa: E731
    for n in range(MAX_ACTIVE_RUNS):
        await lab(repo, clock=clock).submit(ME, {**GOOD_SPEC, "top_n": 10 + n})
    with pytest.raises(LabLimit) as caught:
        await lab(repo, clock=clock).submit(ME, {**GOOD_SPEC, "top_n": 40})
    assert str(MAX_ACTIVE_RUNS) in str(caught.value)
    with pytest.raises(LabLimit):  # a proposal is refused before the model is called
        await lab(repo, llm := FakeLLM(GOOD_SPEC)).propose(ME, "高分股")
    assert llm.calls == []
    await lab(repo, clock=clock).submit(YOU, GOOD_SPEC)  # the limit is per user
    await run_next_strategy(repo, clock=lambda: NOW)
    await lab(repo, clock=clock).submit(ME, {**GOOD_SPEC, "top_n": 40})  # one finished: room again


async def test_sixty_new_runs_a_taipei_day_then_a_fresh_day(market) -> None:
    repo, _ = market
    start = datetime(2027, 4, 1, 3, 0, tzinfo=UTC)  # 11:00 Taipei
    for n in range(MAX_RUNS_PER_DAY):
        run = await lab(repo, clock=lambda n=n: start + timedelta(seconds=n)).submit(
            ME, {**GOOD_SPEC, "top_n": 5 + n % 45, "hold_sessions": (5, 20)[n // 45 % 2]}
        )
        repo.strategy_runs[run.id].status = "done"  # the active limit is not what is tested
    with pytest.raises(LabLimit) as caught:
        await lab(repo, clock=lambda: start + timedelta(hours=1)).submit(
            ME, {**GOOD_SPEC, "name": "n", "sort": "ret_5d"}
        )
    assert str(MAX_RUNS_PER_DAY) in str(caught.value)
    # 00:00 the next Taipei day is 16:00 UTC
    nxt = datetime(2027, 4, 1, 16, 0, tzinfo=UTC)
    run = await lab(repo, clock=lambda: nxt).submit(ME, {**GOOD_SPEC, "sort": "ret_5d"})
    assert run.status == "queued"


async def test_a_run_belongs_to_its_user_and_the_list_is_newest_first(market) -> None:
    repo, _ = market
    ticks = iter(range(100))
    clock = lambda: NOW + timedelta(seconds=next(ticks))  # noqa: E731
    a = await lab(repo, clock=clock).submit(ME, GOOD_SPEC)
    b = await lab(repo, clock=clock).submit(ME, {**GOOD_SPEC, "top_n": 10})
    await lab(repo, clock=clock).submit(YOU, GOOD_SPEC)
    with pytest.raises(LabNotFound):
        await lab(repo).get(YOU, a.id)
    with pytest.raises(LabNotFound):
        await lab(repo).get(ME, uuid4())
    page = await lab(repo).list(ME, limit=1, offset=0)
    assert page.total == 2 and [item.id for item in page.items] == [b.id]
    rest = await lab(repo).list(ME, limit=5, offset=1)
    assert [item.id for item in rest.items] == [a.id]
    assert rest.items[0].name == "高綜合分" and rest.items[0].level is None


async def test_the_worker_part_finishes_a_run_with_result_and_verdict(market) -> None:
    repo, report = market
    run = await lab(repo).submit(ME, GOOD_SPEC)
    assert await run_next_strategy(repo, clock=lambda: NOW + timedelta(minutes=1)) is True
    done = await lab(repo).get(ME, run.id)
    assert done.status == "done" and done.started_at == NOW + timedelta(minutes=1)
    assert done.finished_at is not None and done.error is None
    assert repo.strategy_runs[run.id].panel_batch == report.id
    assert done.result.sample_dates == 23 and done.result.history_dates == 26
    assert done.result.curve is not None
    assert done.result.curve.key == "strategy"
    assert done.verdict.level in {"pass", "weak", "fail", "insufficient"}
    summary = (await lab(repo).list(ME)).items[0]
    assert summary.level == done.verdict.level
    assert summary.excess_return_pct == done.result.curve.excess_return_pct
    assert await run_next_strategy(repo, clock=lambda: NOW) is False


async def test_a_run_whose_panel_is_gone_fails_with_a_plain_reason(market) -> None:
    repo, report = market
    run = await lab(repo).submit(ME, GOOD_SPEC)
    await repo.prune_panel(uuid4())
    assert await run_next_strategy(repo, clock=lambda: NOW) is True
    failed = await lab(repo).get(ME, run.id)
    assert failed.status == "failed" and failed.result is None
    assert "歷史資料" in (failed.error or "")


async def test_an_unexpected_error_is_logged_and_stored_without_internals(
    market, monkeypatch, caplog
) -> None:
    repo, _ = market
    run = await lab(repo).submit(ME, GOOD_SPEC)

    async def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail /srv/app.py")

    monkeypatch.setattr("quant_signal.application.strategy_lab.forward_returns", boom)
    with caplog.at_level("INFO"):
        assert await run_next_strategy(repo, clock=lambda: NOW) is True
    failed = await lab(repo).get(ME, run.id)
    assert failed.status == "failed" and failed.error == FAILED_UNEXPECTED
    assert "secret" not in failed.error
    assert any("secret internal detail" in str(r.exc_info) for r in caplog.records if r.exc_info)
    assert any(f"strategy run {run.id} failed" in r.getMessage() for r in caplog.records)


async def test_a_run_stuck_running_is_requeued_once_then_failed(market) -> None:
    repo, _ = market
    run = await lab(repo).submit(ME, GOOD_SPEC)
    stuck = repo.strategy_runs[run.id]
    stuck.status, stuck.started_at = "running", NOW
    # not yet stale
    soon = NOW + STALE_AFTER - timedelta(seconds=1)
    assert await repo.recover_stale_strategy_runs(started_before=soon - STALE_AFTER, now=soon) == (
        0,
        0,
    )
    later = NOW + STALE_AFTER + timedelta(seconds=1)
    assert await repo.recover_stale_strategy_runs(
        started_before=later - STALE_AFTER, now=later
    ) == (1, 0)
    assert stuck.status == "queued" and stuck.started_at is None and stuck.requeues == 1
    stuck.status, stuck.started_at = "running", later
    end = later + STALE_AFTER + timedelta(seconds=1)
    assert await repo.recover_stale_strategy_runs(started_before=end - STALE_AFTER, now=end) == (
        0,
        1,
    )
    assert stuck.status == "failed" and stuck.error and stuck.finished_at == end


async def test_the_worker_part_recovers_stuck_runs_before_claiming(market) -> None:
    repo, _ = market
    run = await lab(repo).submit(ME, GOOD_SPEC)
    repo.strategy_runs[run.id].status = "running"
    repo.strategy_runs[run.id].started_at = NOW
    later = NOW + STALE_AFTER + timedelta(minutes=1)
    assert await run_next_strategy(repo, clock=lambda: later) is True  # requeued, then run
    assert (await lab(repo).get(ME, run.id)).status == "done"


def test_the_catalogue_holds_scores_and_no_text_metrics() -> None:
    catalogue = lab_catalogue()
    assert {e.kind for e in catalogue} <= {"number", "bool", "score"}
    scores = {e.key for e in catalogue if e.kind == "score"}
    assert {"composite", "momentum", "potential"} <= scores
    assert len({e.key for e in catalogue}) == len(catalogue)
