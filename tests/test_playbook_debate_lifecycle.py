"""How a debate run ends when something goes wrong, who is charged, and what a reader is shown
of the stored debates: previews, outdated results and what changed since."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from test_playbook_debate import Model, Quota, debate, judge, make_world, service_for, side
from test_playbook_service import FRIDAY, STOCKS, A, B, World, at, stock_day

from quant_signal.application import playbook_debate
from quant_signal.application.llm_analysis import LLMProviderError
from quant_signal.application.playbook import PlaybookService
from quant_signal.application.playbook_debate_changes import (
    FORMAT_UPDATED,
    ONLY_DETAILS,
    RULE_NOT_STORED,
    debate_changes,
)
from quant_signal.application.playbook_ports import DebateLimitReached
from quant_signal.settings import Settings


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(playbook_debate, "WRITE_RETRY_WAITS", (0, 0))
    monkeypatch.setattr(playbook_debate, "JUDGE_RETRY_WAIT_SECONDS", 0)


class Hanging(Model):
    """Never answers the first ``times`` calls of each role in ``roles``."""

    def __init__(self, *roles, times=1):
        super().__init__()
        self.left = dict.fromkeys(roles, times)

    async def complete_json(self, system_prompt, payload):
        answer = await super().complete_json(system_prompt, payload)
        role = next(r for r in ("bull", "bear", "judge") if self.prompts[r] == system_prompt)
        if self.left.get(role):
            self.left[role] -= 1
            await asyncio.Event().wait()
        return answer

    @property
    def prompts(self):
        return {
            "bull": playbook_debate.BULL_PROMPT,
            "bear": playbook_debate.BEAR_PROMPT,
            "judge": playbook_debate.JUDGE_PROMPT,
        }


class BrokenWrites:
    """The world's store, whose debate updates raise on the listed calls (from 1), or on
    those ``when`` picks by their fields."""

    def __init__(self, repo, *, when):
        self.repo, self.when, self.failures = repo, when, 0

    def __getattr__(self, name):
        return getattr(self.repo, name)

    async def update_playbook_debate(self, debate_id, **fields):
        if self.when(fields, self.failures):
            self.failures += 1
            raise OSError("the database went away")
        return await self.repo.update_playbook_debate(debate_id, **fields)


async def run_with_store(world, store, model):
    @asynccontextmanager
    async def scope():
        yield store

    service, quota = service_for(world, model), Quota()
    service.repository_scope = scope
    await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    await playbook_debate.wait_for_runs()
    return await service.latest(world.repo, A), quota


# --------------------------------------------------------------------------- limits


def test_the_limits_fit_into_each_other():
    assert playbook_debate.CALL_TIMEOUT_SECONDS == 75
    assert playbook_debate.RUN_TIMEOUT_SECONDS == 240
    assert playbook_debate.STALE_AFTER == timedelta(seconds=300)
    # After the slowest sides a judge that used its time leaves too little for a second try.
    limits = playbook_debate.CALL_TIMEOUT_SECONDS * 3 + playbook_debate.END_RESERVE_SECONDS
    left = playbook_debate.RUN_TIMEOUT_SECONDS - limits
    assert 0 < left < playbook_debate.MIN_RETRY_SECONDS < playbook_debate.CALL_TIMEOUT_SECONDS


class SlowSecondThoughts(Model):
    """The judge's first answer is usable but for its summary; it never gives a second."""

    async def complete_json(self, system_prompt, payload):
        answer = await super().complete_json(system_prompt, payload)
        if system_prompt == playbook_debate.JUDGE_PROMPT and "rejected_reasons" in payload:
            await asyncio.Event().wait()
        return answer


@pytest.mark.parametrize(("least", "calls", "retries"), [(0.01, 4, 1), (10, 3, 0)])
async def test_a_usable_ruling_survives_a_run_short_of_time(monkeypatch, least, calls, retries):
    monkeypatch.setattr(playbook_debate, "RUN_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(playbook_debate, "END_RESERVE_SECONDS", 0.8)
    monkeypatch.setattr(playbook_debate, "MIN_RETRY_SECONDS", least)
    world, model = await make_world(), SlowSecondThoughts(ruling=[judge(summary="漲三成。")])
    found, _, quota = await debate(world, model)
    assert (found.status, found.error, quota.refunds) == ("done", None, 0)
    assert found.result.bull.claims[1].verdict == "stands" and len(model.calls) == calls
    tokens = world.repo.playbook_debates[found.id].tokens
    assert tokens["retries"] == retries and any("judge" in r for r in tokens["reasons"])


@pytest.mark.parametrize("roles", [("bull",), ("bull", "bear"), ("judge",)])
async def test_a_model_call_that_hangs_once_is_retried_and_the_run_is_done(monkeypatch, roles):
    monkeypatch.setattr(playbook_debate, "CALL_TIMEOUT_SECONDS", 0.02)
    world, model = await make_world(), Hanging(*roles)
    found, _, quota = await debate(world, model)
    assert (found.status, found.error) == ("done", None)
    assert (quota.charges, quota.refunds) == (1, 0)
    assert len(model.calls) == 3 + len(roles)
    tokens = world.repo.playbook_debates[found.id].tokens
    assert tokens["retries"] == len(roles) and tokens["totals"]["calls"] == 3 + len(roles)


@pytest.mark.parametrize("role", ["bull", "judge"])
async def test_a_model_call_that_hangs_twice_fails_the_run_and_refunds(monkeypatch, role):
    monkeypatch.setattr(playbook_debate, "CALL_TIMEOUT_SECONDS", 0.02)
    world = await make_world()
    found, _, quota = await debate(world, Hanging(role, times=2))
    assert (found.status, found.error) == ("failed", playbook_debate.ERROR_PROVIDER)
    assert "不扣額度" in found.error and found.preview is None and found.result is None
    assert (quota.charges, quota.refunds) == (1, 1)


@pytest.mark.parametrize(
    ("first", "waits"), [(LLMProviderError("overloaded"), [4]), ({"view": "yes"}, [])]
)
async def test_only_a_provider_error_makes_the_judge_wait(monkeypatch, first, waits):
    monkeypatch.setattr(playbook_debate, "JUDGE_RETRY_WAIT_SECONDS", 4)
    slept, real = [], asyncio.sleep

    async def sleep(seconds):
        slept.extend([seconds] if seconds else [])
        await real(0)

    monkeypatch.setattr(playbook_debate.asyncio, "sleep", sleep)
    world = await make_world()
    found, _, _ = await debate(world, Model(ruling=[first, judge()]))
    assert found.status == "done" and slept == waits


# --------------------------------------------------------------------------- shutting down


async def test_shutting_down_ends_every_run_with_a_refund():
    world = await make_world()
    model = Model()
    model.gate = asyncio.Event()
    service, one, two = service_for(world, model), Quota(), Quota()
    await service.start(world.repo, A, charge=one.charge, refund=one.refund)
    await asyncio.sleep(0)
    await service.start(world.repo, B, charge=two.charge, refund=two.refund)
    await playbook_debate.stop_runs()  # the second run has not taken its first step yet
    assert not playbook_debate._TASKS
    for symbol, quota in ((A, one), (B, two)):
        found = await service.latest(world.repo, symbol)
        assert (found.status, found.error) == ("failed", playbook_debate.ERROR_STOPPED)
        assert (quota.charges, quota.refunds) == (1, 1)
    await playbook_debate.stop_runs()  # nothing to stop


class SlowRefund(Quota):
    """Takes a moment, and fails the first ``errors`` times."""

    def __init__(self, errors=0):
        super().__init__()
        self.errors, self.asked = errors, asyncio.Event()

    async def refund(self):
        self.asked.set()
        await asyncio.sleep(0.02)
        if self.errors:
            self.errors -= 1
            raise OSError("the database went away")
        await super().refund()


@pytest.mark.parametrize(
    ("during", "by_the_loop"), [("write", False), ("write", True), ("refund", False)]
)
async def test_a_run_that_is_already_ending_still_refunds(monkeypatch, during, by_the_loop):
    monkeypatch.setattr(playbook_debate, "WRITE_RETRY_WAITS", (0.02, 0.02))
    world, quota = await make_world(), SlowRefund()
    writing = asyncio.Event()

    def broken(fields, failures):
        if fields["status"] == "failed":
            writing.set()
            return during == "write" and failures < 1
        return False

    store = BrokenWrites(world.repo, when=broken)

    @asynccontextmanager
    async def scope():
        yield store

    service = service_for(world, Model(bull=[RuntimeError("bug")]))
    service.repository_scope = scope
    await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    await (writing if during == "write" else quota.asked).wait()
    if by_the_loop:
        for task in list(playbook_debate._TASKS):
            task.cancel()
        await playbook_debate.wait_for_runs()
        assert (quota.charges, quota.refunds) == (1, 1)
        return
    await playbook_debate.stop_runs()
    found = await service.latest(world.repo, A)
    assert (found.status, found.error) == ("failed", playbook_debate.ERROR_GENERIC)
    assert (quota.charges, quota.refunds) == (1, 1)
    assert not playbook_debate._TASKS and not playbook_debate._ENDING


@pytest.mark.parametrize(("errors", "refunds"), [(1, 1), (2, 1), (3, 0)])
async def test_a_refund_is_tried_again_after_a_database_error(caplog, errors, refunds):
    world, quota = await make_world(), SlowRefund(errors)
    found, _, _ = await debate(world, Model(bull=[RuntimeError("bug")]), quota=quota)
    assert (found.status, quota.charges, quota.refunds) == ("failed", 1, refunds)
    assert ("could not refund" in caplog.text) is (refunds == 0)


async def test_shutting_down_does_not_wait_forever(monkeypatch, caplog):
    monkeypatch.setattr(playbook_debate, "STOP_WAIT_SECONDS", 0.01)

    async def stubborn():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.1)

    task = asyncio.create_task(stubborn())
    playbook_debate._TASKS.add(task)
    task.add_done_callback(playbook_debate._TASKS.discard)
    await playbook_debate.stop_runs()
    assert not task.done() and "did not stop in time" in caplog.text
    await task


# --------------------------------------------------------------------------- the database


@pytest.mark.parametrize("stage", ["checking", "judging"])
async def test_a_stage_that_cannot_be_stored_does_not_end_the_run(stage, caplog):
    world, model = await make_world(), Model()
    store = BrokenWrites(world.repo, when=lambda fields, _: fields["stage"] == stage)
    with caplog.at_level(logging.ERROR):
        found, quota = await run_with_store(world, store, model)
    assert (found.status, quota.charges, quota.refunds) == ("done", 1, 0)
    assert store.failures == 3 and len(model.calls) == 3
    assert f"stage {stage} not stored" in caplog.text


async def test_the_result_is_stored_after_two_failed_writes():
    world, model = await make_world(), Model()
    store = BrokenWrites(world.repo, when=lambda f, failed: f["status"] == "done" and failed < 2)
    found, quota = await run_with_store(world, store, model)
    assert (found.status, found.result.view, store.failures) == ("done", "caution", 2)
    assert (quota.charges, quota.refunds) == (1, 0) and len(model.calls) == 3


async def test_a_result_that_cannot_be_stored_fails_and_refunds():
    world = await make_world()
    store = BrokenWrites(world.repo, when=lambda fields, _: fields["status"] == "done")
    found, quota = await run_with_store(world, store, Model())
    assert (found.status, found.error) == ("failed", playbook_debate.ERROR_GENERIC)
    assert (store.failures, quota.charges, quota.refunds) == (3, 1, 1)


async def test_a_run_that_lost_its_row_does_not_write_again():
    world, writes = await make_world(), []

    class Taken(BrokenWrites):
        async def update_playbook_debate(self, debate_id, **fields):
            writes.append(fields)
            return False

    _, quota = await run_with_store(world, Taken(world.repo, when=None), Model())
    assert len(writes) == 1 and quota.refunds == 1


# --------------------------------------------------------------------------- what is spent


async def test_a_retry_keeps_what_the_failed_attempts_spent():
    world = await make_world()
    down = Model(ruling=[LLMProviderError("down")])
    found, _, _ = await debate(world, down)
    first = world.repo.playbook_debates[found.id].tokens
    assert first["totals"]["calls"] == 4 and "earlier" not in first
    await debate(world, down)
    # A refused charge between them is no attempt and loses nothing.
    refused = Quota(error=PermissionError("used up"))
    with pytest.raises(PermissionError):
        await service_for(world, down).start(
            world.repo, A, charge=refused.charge, refund=refused.refund
        )
    found, _, _ = await debate(world, Model())
    tokens = world.repo.playbook_debates[found.id].tokens
    assert (found.status, tokens["totals"]["calls"]) == ("done", 3)
    assert (tokens["earlier"]["attempts"], tokens["earlier"]["calls"]) == (2, 8)
    assert len(tokens["earlier"]["started"]) == 2


async def test_the_daily_cap_refuses_without_a_charge_and_counts_failures():
    world = await make_world()
    now = [at(FRIDAY, 20)]

    def service(model):
        made = service_for(world, model, clock=lambda: now[0])
        made.settings = Settings(_env_file=None, playbook_debate_daily_cap=2)
        return made

    async def start(model, symbol):
        now[0] += timedelta(minutes=1)
        quota = Quota()
        try:
            return await service(model).start(
                world.repo, symbol, charge=quota.charge, refund=quota.refund
            ), quota
        except DebateLimitReached as exc:
            return str(exc), quota
        finally:
            await playbook_debate.wait_for_runs()

    # Two attempts on one row: the first failed and was refunded, but it was a start.
    _, quota = await start(Model(ruling=[LLMProviderError("down")]), A)
    assert quota.refunds == 1
    await start(Model(), A)
    model = Model()
    refused, quota = await start(model, B)
    assert refused == "今天全站的辯論次數已達上限，明天再試。"
    assert (quota.charges, quota.refunds, model.calls) == (0, 0, [])
    assert await service(model).latest(world.repo, B) is None  # nothing failed for the reader
    # A finished debate starts nothing, so it is still answered.
    stored, quota = await start(model, A)
    assert (stored.status, quota.charges) == ("done", 0)
    now[0] = at(FRIDAY + timedelta(days=1), 0)  # midnight in Taipei
    _, quota = await start(model, B)
    assert quota.charges == 1 and model.calls


async def test_an_attempt_killed_during_the_first_calls_counts_against_the_cap():
    world, now = await make_world(), [at(FRIDAY, 20)]
    killed = Model()
    killed.gate = asyncio.Event()
    quota = Quota()
    service = service_for(world, killed, clock=lambda: now[0])
    started = await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    for _ in range(10):
        await asyncio.sleep(0)
    assert len(killed.calls) == 2
    row = world.repo.playbook_debates[started.id].model_copy(deep=True)
    for task in list(playbook_debate._TASKS):
        task.cancel()
    await playbook_debate.wait_for_runs()
    world.repo.playbook_debates[row.id] = row  # a killed process stores no failure
    now[0] += timedelta(minutes=6)
    again = service_for(world, Model(), clock=lambda: now[0])
    await again.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    await playbook_debate.wait_for_runs()
    assert await world.repo.count_playbook_debate_starts(at(FRIDAY, 0)) == 2


# --------------------------------------------------------------------------- the preview


async def test_the_checked_sides_are_shown_while_the_judge_works(monkeypatch):
    world = await make_world()
    judging, go = asyncio.Event(), asyncio.Event()

    class Slow(Model):
        async def complete_json(self, system_prompt, payload):
            if system_prompt == playbook_debate.JUDGE_PROMPT:
                judging.set()
                await go.wait()
            return await super().complete_json(system_prompt, payload)

    bear = side("S")
    bear["claims"][1]["checks"] = [{"left": "price.close", "op": "lt", "right": "price.close"}]
    service, quota = service_for(world, Slow(bear=[bear])), Quota()
    started = await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    assert started.preview is None
    await judging.wait()

    async def not_computed(self, *args, **kwargs):
        raise AssertionError("a running debate is answered without the verdict")

    with monkeypatch.context() as patch:
        patch.setattr(PlaybookService, "for_symbol", not_computed)
        shown = await service.latest(world.repo, "1111")
    assert (shown.status, shown.stage, shown.result) == ("running", "judging", None)
    assert [c.id for c in shown.preview.bull.claims] == ["B1", "B2"]
    claims = [*shown.preview.bull.claims, *shown.preview.bear.claims]
    assert all(c.verdict is None and c.reason == [] for c in claims)
    assert [c.status for c in shown.preview.bear.claims] == ["accepted", "returned"]
    used = {i for c in claims for i in c.fact_ids} | {shown.preview.bull.concede.fact_id}
    assert {f.id for f in shown.preview.facts} == used
    # A second reader's POST joins the run.
    other = await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    assert other.preview == shown.preview and quota.charges == 1
    go.set()
    await playbook_debate.wait_for_runs()
    done = await service.latest(world.repo, A)
    # A claim on the bare close is capped at weak; the rank inside the list stands.
    assert [c.verdict for c in done.result.bull.claims] == ["weak", "stands"]
    assert done.preview is None


async def test_the_preview_shows_the_claims_the_result_will_show():
    """Same ids, texts and ceilings, whatever was dropped before the program numbered them."""
    world = await make_world()
    bull = side(
        "X",
        "大盤 {{market.state}} 有利",
        "歷史勝率 {{odds.win_rate_pct}}",  # a second claim on the card alone: left out
        "漲了三成",  # dropped
        "名次 {{stock.rank.surprise}}",
        strongest="X4",
    )
    judging, go = asyncio.Event(), asyncio.Event()

    class Slow(Model):
        async def complete_json(self, system_prompt, payload):
            if system_prompt == playbook_debate.JUDGE_PROMPT:
                judging.set()
                await go.wait()
            return await super().complete_json(system_prompt, payload)

    model, quota = Slow(bull=[bull], ruling=[judge(strongest_bull=None)]), Quota()
    service = service_for(world, model)
    await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    await judging.wait()
    preview = (await service.latest(world.repo, A)).preview
    go.set()
    await playbook_debate.wait_for_runs()
    result = (await service.latest(world.repo, A)).result
    # What the judge was sent and ruled on carries the same ids too.
    sent = next(payload for role, payload in model.calls if role == "judge")
    for name, ids in (("bull", ["B1", "B2"]), ("bear", ["S1", "S2"])):
        early, final = getattr(preview, name), getattr(result, name)
        assert [c.id for c in early.claims] == [c["id"] for c in sent[name]["claims"]] == ids
        ruled = {"verdict": None, "reason": [], "ceiling_note": None}
        assert [c.model_copy(update=ruled) for c in final.claims] == early.claims
        assert early.concede == final.concede
    assert [c.max_verdict for c in preview.bull.claims] == ["stands", "stands"]
    assert preview.bull.strongest == result.bull.strongest == "B2"
    assert {f.id for f in preview.facts} <= {f.id for f in result.facts}


@pytest.mark.parametrize("abandoned", [False, True])
async def test_a_row_claimed_again_gets_a_new_start_time(abandoned):
    """The page tells a new run from the row it already showed by ``id`` or ``started_at``."""
    world = await make_world()
    now = [at(FRIDAY, 20)]
    model = Model(ruling=[LLMProviderError("down")])
    if abandoned:
        model.gate = asyncio.Event()
    quota = Quota()
    service = service_for(world, model, clock=lambda: now[0])
    first = await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    if abandoned:
        await asyncio.sleep(0)
    else:
        await playbook_debate.wait_for_runs()
    now[0] += timedelta(seconds=301 if abandoned else 1)
    before = await service.latest(world.repo, A)
    assert (before.id, before.status, before.started_at) == (first.id, "failed", first.started_at)
    new = service_for(world, Model(), clock=lambda: now[0])
    again = await new.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    assert (again.id, again.status, again.started_at) == (first.id, "running", now[0])
    assert again.started_at > before.started_at
    if abandoned:
        model.gate.set()
    await playbook_debate.wait_for_runs()
    done = await new.latest(world.repo, A)
    assert (done.id, done.status, done.started_at) == (first.id, "done", now[0])


async def test_an_abandoned_run_shows_no_preview():
    world = await make_world()
    now = [at(FRIDAY, 20)]
    found, _, _ = await debate(world, Model())
    row = world.repo.playbook_debates[found.id]
    preview = {k: v for k, v in row.payload.items() if k in ("bull", "bear", "facts")}
    world.repo.playbook_debates[row.id] = row.model_copy(
        update={
            "status": "running", "stage": "judging", "payload": preview,
            "started_at": now[0], "finished_at": None,
        }
    )
    service = service_for(world, Model(), clock=lambda: now[0])
    now[0] += timedelta(seconds=299)
    assert (await service.latest(world.repo, A)).preview is not None
    now[0] += timedelta(seconds=2)
    shown = await service.latest(world.repo, A)
    assert (shown.status, shown.error) == ("failed", playbook_debate.ERROR_INTERRUPTED)
    assert shown.preview is None and shown.result is None


# --------------------------------------------------------------------------- outdated debates


async def test_a_new_prompt_version_makes_the_old_result_outdated(monkeypatch):
    world = await make_world()
    old, _, _ = await debate(world, Model())
    monkeypatch.setattr(playbook_debate, "PROMPT_VERSION", "playbook_debate_next")
    service, model = service_for(world, Model()), Model()
    shown = await service.latest(world.repo, A)
    assert (shown.id, shown.status, shown.outdated) == (old.id, "done", True)
    assert shown.changes == [FORMAT_UPDATED] and shown.result == old.result
    found, started, quota = await debate(world, model)
    assert started.status == "running" and quota.charges == 1 and len(model.calls) == 3
    assert (found.id != old.id, found.outdated) == (True, False)


async def test_another_model_makes_the_old_result_outdated():
    world = await make_world()
    old, _, _ = await debate(world, Model())
    other = Model()
    other.model_name = "another"
    shown = await service_for(world, other).latest(world.repo, A)
    assert (shown.id, shown.outdated, shown.changes) == (old.id, True, [FORMAT_UPDATED])


async def test_a_failed_new_run_is_told_beside_the_older_debate_for_a_while():
    world = await World().fill(stats=None)
    await world.service.build_day(at(FRIDAY, 23))
    now = [at(FRIDAY, 22)]
    first = service_for(world, Model(), clock=lambda: now[0])
    old = await first.start(world.repo, A, charge=Quota().charge, refund=Quota().refund)
    await playbook_debate.wait_for_runs()
    await world.set_stats("enough")
    now[0] += timedelta(hours=1)
    service = service_for(world, Model(bull=[RuntimeError("bug")]), clock=lambda: now[0])
    quota = Quota()
    await service.start(world.repo, A, charge=quota.charge, refund=quota.refund)
    await playbook_debate.wait_for_runs()
    shown = await service.latest(world.repo, A)
    assert (shown.id, shown.status, shown.outdated) == (old.id, "done", True)
    assert shown.result is not None and shown.changes and quota.refunds == 1
    assert shown.error == playbook_debate.ERROR_GENERIC
    now[0] += timedelta(minutes=11)
    shown = await service.latest(world.repo, A)
    assert (shown.id, shown.status, shown.outdated) == (old.id, "done", True)
    assert shown.error is None
    # A start refused by the quota does not hide it either.
    with pytest.raises(PermissionError):
        await service.start(
            world.repo, A, charge=Quota(error=PermissionError()).charge, refund=quota.refund
        )
    assert (await service.latest(world.repo, A)).id == old.id


async def test_evidence_that_returns_to_the_debated_one_is_current_again():
    world = await World().fill(stats=None)
    await world.service.build_day(at(FRIDAY, 23))
    first, _, _ = await debate(world, Model())
    stats = dict(world.repo.playbook_stats)
    await world.set_stats("enough")
    second, _, _ = await debate(world, Model())
    assert second.id != first.id
    world.repo.playbook_stats.clear()
    world.repo.playbook_stats.update(stats)
    shown = await service_for(world, Model()).latest(world.repo, A)
    assert (shown.id, shown.outdated) == (first.id, False)


def _with_rule(world, debate_id, rule):
    """``rule`` None: a row as it was stored before the rule conclusion was."""
    row = world.repo.playbook_debates[debate_id]
    payload = {name: value for name, value in row.payload.items() if name != "rule"}
    payload |= {"rule": rule} if rule else {}
    world.repo.playbook_debates[debate_id] = row.model_copy(update={"payload": payload})


@pytest.mark.parametrize("stored_rule", [True, False])
async def test_changed_evidence_is_listed_with_and_without_the_stored_rule(stored_rule):
    """A v2 row has no ``rule``: it still loads, and says what cannot be compared."""
    world = await World().fill(stats=None)
    await world.service.build_day(at(FRIDAY, 23))
    old, _, _ = await debate(world, Model())
    rule = {"status": "wait", "headline": "x", "close": 90.0, "market_state": "可進場"}
    _with_rule(world, old.id, rule if stored_rule else None)
    await world.set_stats("enough")
    shown = await service_for(world, Model()).latest(world.repo, A)
    assert shown.outdated and shown.result.view == old.result.view
    if stored_rule:
        assert shown.changes == ["規則結論：等待 → 可進場", "收盤：90 元 → 100 元"]
    else:
        assert shown.changes == [RULE_NOT_STORED]


async def test_a_later_day_lists_what_changed_since_a_real_run():
    """From the run's own stored result to the sentences: nothing is put in by hand."""
    world = await World(market_up=False).fill()
    await world.service.build_day(at(FRIDAY, 23))
    bull = side(
        "B", "名次 {{stock.rank.surprise}}", "最新名次 {{stock.rank_now.surprise}}"
    )
    old, _, _ = await debate(world, Model(bull=[bull]))
    facts = {fact.id: fact for fact in (await world.verdict(A)).facts}
    rule = old.result.rule
    assert (rule.status, rule.close) == ("wait", facts["price.close"].value)
    assert rule.market_state == facts["market.state"].text == "空手"

    # The next Wednesday: the same list, a market back above its line, a rank that slipped.
    wednesday = FRIDAY + timedelta(days=5)
    later = await World(last=wednesday).fill()
    await later.set_snapshot(wednesday, {A: {"score": 60.0}})
    await later.repo.upsert_market_stock_days(
        [stock_day(symbol, wednesday, close=112.5) for symbol in STOCKS]
    )
    await later.service.build_day(at(wednesday, 23))
    later.repo.playbook_debates.update(world.repo.playbook_debates)
    service = service_for(later, Model())
    service.playbook = lambda repo: PlaybookService(
        repo, rulebooks=[later.book], clock=lambda: at(wednesday, 23)
    )
    shown = await service.latest(later.repo, A)
    assert (shown.id, shown.outdated, shown.result) == (old.id, True, old.result)
    assert shown.changes == [
        "規則結論：等待 → 可進場",
        "大盤規則：空手 → 可進場",
        "營收驚奇最新名次：第 1 名 → 第 5 名，掉出續抱範圍（前 3 名）",
        "收盤：100 元 → 112.5 元",
    ]


async def test_the_program_names_each_kind_of_change():
    world = await make_world()
    verdict, book = await world.verdict(A), world.book
    facts = {fact.id: fact.model_dump(mode="json") for fact in verdict.facts}
    setup = book.setups[0]
    rank = facts[f"stock.rank.{setup.key}"]
    now_rank = facts[f"stock.rank_now.{setup.key}"]
    rule = {"status": verdict.status, "headline": "x", "close": 100.0, "market_state": "可進場"}

    def changes(rule=rule, **stored):
        listed = [{**facts[name.replace("__", ".")], **new} for name, new in stored.items()]
        return debate_changes({"rule": rule, "facts": listed}, verdict, book)

    assert changes() == [ONLY_DETAILS]
    assert changes(market__state={"text": "空手"}) == ["大盤規則：空手 → 可進場"]
    assert changes({**rule, "market_state": "空手"}) == ["大盤規則：空手 → 可進場"]
    # Wording of another kind is not compared with the state.
    assert changes({**rule, "market_state": "大盤在季線上"}) == [ONLY_DETAILS]
    assert changes(None, price__close={"value": 95.5}) == [
        RULE_NOT_STORED,
        "收盤：95.5 元 → 100 元",
    ]

    def ranks(name, fact, value):
        stored = {**fact, "value": value, "text": f"第 {value} 名"}
        return debate_changes({"rule": rule, "facts": [stored]}, verdict, book)

    out = setup.top_n + 5
    assert ranks("rank", rank, out) == [
        f"{rank['label']}：第 {out} 名 → {rank['text']}，進入名單範圍（前 {setup.top_n} 名）"
    ]
    assert ranks("rank", rank, rank["value"] + 1) == [
        f"{rank['label']}：第 {rank['value'] + 1} 名 → {rank['text']}"
    ]
    verdict = verdict.model_copy(
        update={"facts": [f for f in verdict.facts if not f.id.startswith("stock.rank_now")]}
    )
    assert ranks("rank_now", now_rank, 1) == [
        f"{now_rank['label']}：第 1 名 → 沒有名次，掉出續抱範圍（前 {setup.keep_top} 名）"
    ]
