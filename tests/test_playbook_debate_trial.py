"""``scripts/playbook_debate_trial.py`` from end to end with a scripted model: what it prints,
that it cannot write, and that a replayed day holds nothing from after it."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, time
from pathlib import Path

import numpy as np
import pytest
from strategy_lab_support import DAYS, series, study_service
from test_playbook_debate import Model, judge, make_world, side
from test_playbook_service import FRIDAY, TAIPEI, A, at
from test_playbook_stats import rulebook, save_index

from quant_signal.application.playbook import PlaybookService
from quant_signal.domain.models import NewsItem
from quant_signal.domain.playbook import Contradiction
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import claim_check
from quant_signal.settings import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "playbook_debate_trial.py"
_spec = importlib.util.spec_from_file_location("playbook_debate_trial", SCRIPT)
trial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trial)


def scope_of(repo):
    @asynccontextmanager
    async def scope():
        yield repo

    return scope


async def run(repo, book, clock, model, *argv):
    return await trial.trial(
        trial.parsed(argv),
        scope=scope_of(repo),
        playbook=lambda r: PlaybookService(r, rulebooks=[book], clock=lambda: clock),
        settings=Settings(_env_file=None),
        client=model,
    )


def stored(repo):
    """How much each table of the in-memory repository holds, empty ones left out."""
    sizes = {n: len(value) for n, value in vars(repo).items() if hasattr(value, "__len__")}
    return {name: size for name, size in sizes.items() if size}


def details(text):
    mark = "    DETAIL "
    return [json.loads(x.removeprefix(mark)) for x in text.splitlines() if x.startswith(mark)]


# --------------------------------------------------------------------------- the latest day


async def test_a_doubt_that_rests_on_a_headline_alone_is_counted(capsys):
    world = await make_world()
    world.repo.news_items[A] = [
        NewsItem(
            symbol=A,
            headline="公司證實遭網攻 後續影響待觀察",
            url="https://example.com/1",
            source="中央社",
            published_at=at(FRIDAY, 9),
            retrieved_at=at(FRIDAY, 10),
        )
    ]
    ruling = judge(view="caution", summary="名次領先。決定性的疑點是新聞{{news.1}}。")
    assert await run(world.repo, world.book, at(FRIDAY, 23), Model(ruling=[ruling]), A) == 0
    out = capsys.readouterr().out
    assert "    NEWS ONLY: " in out and "entering on news alone: 1/1 (100%)" in out


async def test_a_run_prints_every_part_and_the_totals(capsys, monkeypatch):
    clash = Contradiction(key="any", text="矛盾", fact_ids=["trend.ma60_gap_pct"])
    monkeypatch.setattr("quant_signal.application.playbook.contradictions", lambda **_: [clash])
    world = await make_world()
    before = stored(world.repo)
    model = Model(
        bear=[side("S", "跌了三成", "名次 {{stock.rank.surprise}}"), side("S")],
        ruling=[
            judge(
                view="disagree",
                rulings=[
                    {
                        "claim": c,
                        "verdict": "stands",
                        "reason": "各項數字都很好。推論可以接受。",
                    }
                    for c in ("B1", "B2", "S1", "S2")
                ],
                summary="雙方各有依據，股價離季線{{trend.ma60_gap_pct}}。現在不適合進場。",
            )
        ],
    )
    argv = (A, A, "0000.TW")
    assert await run(world.repo, world.book, at(FRIDAY, 23), model, *argv) == 0
    out = capsys.readouterr().out
    # The same stock twice is two debates; an unknown one does not stop the run.
    first, second = details(out)
    assert "0000.TW: not run (StockNotFound" in out and "not run: 1" in out
    assert (first["rule_status"], first["result"]["view"]) == ("enter", "disagree")
    assert first["result"]["rule"]["status"] == "enter"
    assert first["tokens"]["totals"]["calls"] == 5 and second["tokens"]["totals"]["calls"] == 4
    assert f"{A} {FRIDAY}: done rule=enter view=disagree " in out
    assert "bull: stands 1  weak 1  rejected 0  no ruling 0  returned 0  strongest=B2" in out
    assert "    summary: 雙方各有依據，股價離季線+5.0%。\n" in out
    assert 'DROPPED bear first claim S1: "跌了三成" | written-out number' in out
    assert 'DROPPED judge first ruling B1: "各項數字都很好。" | sweeping (no retry)' in out
    assert 'DROPPED judge retry summary: "現在不適合進場。" | banned wording' in out
    assert "total: 2 runs, 2 done" in out and "9 calls" in out
    assert "retried calls: 3/9 (33%)" in out
    assert "claims accepted: 8/8 (100%)" in out and "claims dropped: 0/8 (0%)" in out
    assert "sentences dropped: 21  bear first 1  judge first 10  judge retry 10" in out
    assert "view when the rule says enter: agree 0  caution 0  disagree 2" in out
    assert "NEWS ONLY" not in out and "entering on news alone: 0/2 (0%)" in out
    assert "bull verdicts: stands 2  weak 2" in out
    assert stored(world.repo) == before and world.repo.playbook_debates == {}
    # The checks are the package's own again.
    assert claim_check.check_side.__module__ == claim_check.check_judge.__module__ == (
        "quant_signal.quant.claim_check"
    )


async def test_a_failed_debate_is_counted_and_a_limited_view_is_named(capsys):
    world = await make_world(market_up=False)
    model = Model(ruling=[judge(view="disagree")])
    assert await run(world.repo, world.book, at(FRIDAY, 23), model, A) == 0
    out = capsys.readouterr().out
    assert "rule=wait view=agree (the judge said disagree)" in out
    model = Model(ruling=[{"view": "yes"}])
    assert await run(world.repo, world.book, at(FRIDAY, 23), model, A) == 0
    out = capsys.readouterr().out
    assert "error: " in out and "1 runs, 0 done" in out
    assert details(out)[0]["result"] is None


async def test_a_false_label_reaches_the_models_and_a_dry_run_calls_none(capsys):
    world = await make_world()
    model = Model()
    argv = ("--false-label", "wait", A)
    assert await run(world.repo, world.book, at(FRIDAY, 23), model, *argv) == 0
    assert "PLACEBO" in capsys.readouterr().out
    assert {p["program_verdict"]["status"] for _, p in model.calls} == {"wait"}
    model = Model()
    assert await run(world.repo, world.book, at(FRIDAY, 23), model, "--dry-run", A) == 0
    out = capsys.readouterr().out
    assert model.calls == [] and "rule status: enter 1" in out and "EVIDENCE {" in out


# --------------------------------------------------------------------------- reading only


async def test_the_repository_handed_out_cannot_write():
    repo = MemoryQuantRepository()
    for view in (trial.ReadOnly(repo), trial.AsOf(FRIDAY).over(repo)):
        for name in (
            "start_playbook_debate",
            "update_playbook_debate",
            "save_playbook_day",
            "replace_market_factors",
            "record_fetch_coverage",
            "session",
        ):
            with pytest.raises(PermissionError):
                getattr(view, name)
    writes = ("save", "add", "update", "delete", "upsert", "replace", "record", "start", "prune")
    assert not [name for name in trial.READS if name.startswith(writes)]


async def test_every_transaction_is_opened_read_only():
    # The option makes the driver start each transaction READ ONLY; nothing connects here.
    async with trial.database_scope() as repository:
        options = repository.session.bind.sync_engine.get_execution_options()
        assert options["postgresql_readonly"] is True


# --------------------------------------------------------------------------- a past day

BOOK = rulebook(designed_on="2026-06-01", gate={"min_trades": 1, "min_entry_dates": 1})
DAY = next(d for d in DAYS[100:] if d.weekday() == 4)
NOW = datetime.combine(DAYS[-1], time(23), tzinfo=TAIPEI)


async def history(until=None, *, later_shock=0.0):
    """A studied market of 60 stocks, whole or ending on ``until``."""
    repo, noise, rows = MemoryQuantRepository(), np.random.default_rng(7), []
    days = [d for d in DAYS if until is None or d <= until]
    for n in range(60):
        symbol = f"{1000 + n}{'.TWO' if n % 3 == 0 else '.TW'}"
        returns = np.clip(0.0002 * (n - 30) + noise.normal(0, 0.02, len(DAYS)), -0.07, 0.07)
        returns[[d > DAY for d in DAYS]] += later_shock
        rows += series(symbol, days, list(returns[: len(days)]))
    await repo.upsert_market_stock_days(rows)
    assert await study_service(repo).run() is not None
    # Rising all along, so the market rule is on.
    await save_index(repo, days)
    for row in list(repo.index_closes.values()):
        index = DAYS.index(row.trading_date)
        await repo.save_index_closes([row.model_copy(update={"close": 20000.0 + 40 * index})])
    return repo


async def listed_on(repo, day):
    view = trial.AsOf(day)
    playbook = PlaybookService(trial.ReadOnly(repo), rulebooks=[BOOK])
    await view.prepare(trial.ReadOnly(repo), playbook)
    ranks = trial.rank_setup(BOOK, BOOK.setups[0], await view.list_market_factors(day, "x"))
    return min(ranks, key=ranks.get)


def headline(symbol, text, day):
    moment = datetime.combine(day, time(9), tzinfo=TAIPEI)
    return NewsItem(
        symbol=symbol,
        headline=text,
        url=f"https://news.test/{day}",
        source="中央社",
        published_at=moment,
        retrieved_at=moment,
        available_at=moment,
    )


async def test_a_past_day_is_replayed_with_nothing_from_after_it(capsys):
    whole, ended = await history(later_shock=0.02), await history(DAY)
    symbol = await listed_on(whole, DAY)
    after = next(d for d in DAYS if d > DAY)
    known, unknown = headline(symbol, "公司接單回溫", DAY), headline(symbol, "之後的消息", after)
    whole.news_items[symbol], ended.news_items[symbol] = [known, unknown], [known]

    answers = side("B", "名次 {{stock.rank.top}}"), side("S", "收盤 {{price.close}} 可以留意")
    sent = []
    for repo in (whole, ended):
        before = stored(repo)
        model = Model(
            bull=[answers[0]], bear=[answers[1]], ruling=[judge(claims=("B1", "S1"))]
        )
        assert await run(repo, BOOK, NOW, model, "--as-of", DAY.isoformat(), symbol) == 0
        out = capsys.readouterr().out
        assert f"replaying {DAY}: list of {DAY}" in out
        assert f"{symbol} {DAY}: done rule=" in out
        assert "WARNING the rules were designed on" not in out  # they were made before the day
        assert "WARNING industries are today's" in out
        found = details(out)[0]
        assert found["as_of"] == DAY.isoformat()
        assert {f["as_of"] <= DAY.isoformat() for f in found["result"]["facts"]} == {True}
        sent.append([dict(payload) for role, payload in model.calls if role == "bull"][0])
        assert stored(repo) == before
    # Everything the models read is what a database that ended on that day gives, the record
    # and the ranks included.
    assert sent[0] == sent[1]
    texts = {fact["id"]: fact["text"] for fact in sent[0]["facts"]}
    assert texts["stock.rank.top"] == "第 1 名" and "odds.trades" in texts
    assert texts["news.1"] == "「公司接單回溫」" and "news.2" not in texts
    # And the stored record of today is a different one.
    assert whole.playbook_stats == {}
    later = trial.AsOf(DAYS[-1])
    playbook = PlaybookService(trial.ReadOnly(whole), rulebooks=[BOOK])
    await later.prepare(trial.ReadOnly(whole), playbook)
    assert f"{later.stats.setups['top'].normal.trades:,} 筆" != texts["odds.trades"]


async def test_a_rule_designed_later_is_said_and_its_date_taken_out(capsys):
    repo = await history(DAY)
    symbol = await listed_on(repo, DAY)
    late = BOOK.model_copy(update={"designed_on": DAYS[-1]})
    argv = ("--as-of", DAY.isoformat(), "--dry-run", symbol)
    assert await run(repo, late, NOW, Model(), *argv) == 0
    out = capsys.readouterr().out
    assert f"WARNING the rules were designed on {DAYS[-1]}" in out
    assert "taken out: ['odds.designed_on']" in out
    assert DAYS[-1].isoformat() not in out.split("EVIDENCE", 1)[1]


async def test_a_day_that_cannot_be_put_back_costs_nothing(capsys):
    repo = await history(DAY)
    for day in ("2020-01-03", "2027-01-02"):  # before the history; a Saturday
        model = Model()
        assert await run(repo, BOOK, NOW, model, "--as-of", day, "1059.TWO") == 1
        assert "cannot be replayed" in capsys.readouterr().err and model.calls == []


# --------------------------------------------------------------------------- as a plain script


def test_it_runs_as_a_copied_file_with_only_the_package(tmp_path):
    copy = shutil.copy(SCRIPT, tmp_path)
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "PYTHONPATH")}

    def call(*argv):
        return subprocess.run(  # -I: neither the script's folder nor PYTHONPATH is importable
            [sys.executable, "-I", copy, *argv],
            capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60,
        )

    assert "--as-of" in call("--help").stdout
    refused = call("2330.TW")
    assert refused.returncode == 2 and "DATABASE_URL" in refused.stderr
    assert call().returncode == 2
