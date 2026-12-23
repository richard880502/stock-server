"""The playbook's historical statistics job over the in-memory store: what is computed, when
it is computed again, when nothing is stored, and how the backtests worker runs it."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from strategy_lab_support import DAYS, GOOD_SPEC, ME, NOW, series, study_service

from quant_signal.application.factor_study import study_rules
from quant_signal.application.factor_study_inputs import snapshot_definition
from quant_signal.application.playbook_stats import _Inputs, compute_playbook_stats, replay_history
from quant_signal.application.screener import PRESET_BY_KEY, VERSION
from quant_signal.application.strategy_lab import MarketCache, StrategyLab, run_next_strategy
from quant_signal.domain.market_position import IndexClose
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import playbook_rules as rules
from quant_signal.workers import backtests as worker

# A Saturday night in Taipei, outside the trading session.
NIGHT = datetime(2027, 3, 27, 12, 0, tzinfo=UTC)
# A Monday, 10:00 in Taipei.
MORNING = datetime(2027, 3, 29, 2, 0, tzinfo=UTC)


def rulebook(name="main", status="active", **changes):
    data = {
        "id": name,
        "version": 1,
        "status": status,
        "label": name,
        "designed_on": "2027-01-01",
        "min_turnover": 50_000_000,
        "market": {"kind": "quarter_line", "index": "TW", "window": 10, "confirm": 2},
        "setups": [
            {"key": "top", "label": "綜合", "preset": "balanced", "top_n": 10, "keep_top": 15}
        ],
        "entry": {"trigger": "weekly_review", "valid_sessions": 5},
        "exits": [{"kind": "market_off"}, {"kind": "rank_drop"}],
        "avoid": [{"kind": "disposition"}],
        "cost": {"buy_pct": 0.2425, "sell_pct": 0.5425},
        "gate": {"min_trades": 5, "min_entry_dates": 2},
    }
    data.update(changes)
    return rules.parse_rulebook(json.dumps(data), PRESET_BY_KEY)


BOOKS = [
    rulebook(),
    rulebook(
        "trial",
        "shadow",
        exits=[{"kind": "time_stop", "sessions": 10}],
        entry={"trigger": "revenue_day", "valid_sessions": 5},
    ),
    rulebook("old", "retired"),
]


async def save_index(repo, days):
    # Rising, then falling, then rising again: the market rule turns off and on.
    moves = [40 if i < 90 else -60 if i < 115 else 50 for i in range(len(days))]
    await repo.save_index_closes(
        [
            IndexClose(
                market="TW",
                trading_date=day,
                close=float(20000 + sum(moves[: i + 1])),
                source="test",
                available_at=datetime.combine(day, time(10), tzinfo=UTC),
            )
            for i, day in enumerate(days)
        ]
    )


@pytest.fixture
async def repo():
    store = MemoryQuantRepository()
    noise = np.random.default_rng(7)
    rows = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        returns = 0.0002 * (n - 30) + noise.normal(0, 0.02, len(DAYS))
        rows += series(f"{1000 + n}{suffix}", DAYS, list(np.clip(returns, -0.07, 0.07)))
    await store.upsert_market_stock_days(rows)
    assert await study_service(store).run() is not None
    await save_index(store, DAYS)
    return store


async def compute(store, books=BOOKS, **kwargs):
    kwargs.setdefault("cache", MarketCache())
    kwargs.setdefault("clock", lambda: NIGHT)
    return await compute_playbook_stats(store, rulebooks=books, **kwargs)


async def stored(store, book):
    report = await store.latest_factor_study(VERSION)
    return await store.get_playbook_stats(
        book.id, book.version, rules.spec_hash(book), report.id
    )


async def test_active_and_shadow_rules_are_computed_once(repo, monkeypatch, caplog) -> None:
    definitions = (snapshot_definition(), study_rules())
    with caplog.at_level(logging.INFO):
        assert await compute(repo) == 2
    assert (snapshot_definition(), study_rules()) == definitions
    assert await stored(repo, BOOKS[2]) is None  # retired

    for book in BOOKS[:2]:
        stats = await stored(repo, book)
        assert stats.seconds > 0
        found = stats.setups["top"]
        assert found.normal is not None and found.normal.trades > 0
        assert found.normal.baseline_pct is not None
        assert found.market_ignored is not None
        assert found.evidence_grade in ("enough", "weak", "poor")
    assert sum("computed in" in record.getMessage() for record in caplog.records) == 2

    async def never(*args):
        raise AssertionError("computed again")

    monkeypatch.setattr(repo, "load_panel_day", never)
    assert await compute(repo) == 0
    # A label changes no number; a parameter does.
    assert await compute(repo, [rulebook(label="renamed")]) == 0
    monkeypatch.undo()
    changed = rulebook(min_turnover=60_000_000)
    assert await compute(repo, [changed, BOOKS[1]]) == 1
    assert await stored(repo, changed) is not None


def test_the_replay_knows_late_reviews_and_days_missing_from_the_history() -> None:
    # Thursday 2026-12-10 ended its week without notice; Tuesday the 15th is not stored.
    days = [date(2026, 12, day) for day in (7, 8, 9, 10, 14, 16, 17, 18)]
    book = BOOKS[0]
    history = replay_history(_Inputs(book, np.ones(len(days))), days, {})
    assert history.known_on == {days[3]: days[4], days[7]: days[7]}
    assert list(history.spans) == [1, 1, 1, 1, 2, 2, 1, 1]


async def test_a_new_batch_is_computed_again(repo) -> None:
    assert await compute(repo) == 2
    old = (await stored(repo, BOOKS[0])).batch
    report = (await repo.latest_factor_study(VERSION)).model_copy(
        update={"id": uuid4(), "computed_at": datetime(2027, 3, 1, tzinfo=UTC)}
    )
    await repo.copy_panel_days(report.id, {day: batch for batch, day in list(repo.panel_store)})
    await repo.save_factor_study(report)
    assert await compute(repo) == 2
    assert (await stored(repo, BOOKS[0])).batch == report.id != old


async def test_a_history_replaced_midway_stores_nothing(repo, monkeypatch) -> None:
    original = repo.load_panel_day
    calls = []

    async def vanishing(batch, day):
        calls.append(day)
        return None if len(calls) > 10 else await original(batch, day)

    monkeypatch.setattr(repo, "load_panel_day", vanishing)
    assert await compute(repo) == 0
    assert not repo.playbook_stats
    monkeypatch.undo()
    assert await compute(repo) == 2


async def test_nothing_runs_or_is_stored_in_the_trading_session(repo) -> None:
    assert await compute(repo, clock=lambda: MORNING) == 0
    ticks = []

    def opening() -> datetime:
        ticks.append(None)
        return NIGHT if len(ticks) < 5 else MORNING

    assert await compute(repo, clock=opening) == 0
    assert not repo.playbook_stats


async def test_index_closes_that_end_early_are_waited_for(repo) -> None:
    repo.index_closes.clear()
    await save_index(repo, DAYS[:-10])
    assert await compute(repo) == 0
    assert not repo.playbook_stats


async def test_queued_strategy_runs_go_before_the_next_sample_date(repo, monkeypatch) -> None:
    lab = StrategyLab(repo, clock=lambda: NOW)
    queued = await lab.submit(ME, GOOD_SPEC)
    order = []
    original = repo.load_panel_day

    async def loading(batch, day):
        order.append("date")
        return await original(batch, day)

    async def run_queued() -> None:
        if await run_next_strategy(repo, clock=lambda: NOW):
            order.append("strategy done")

    monkeypatch.setattr(repo, "load_panel_day", loading)
    released = []

    async def release() -> None:
        released.append(None)

    assert await compute(repo, release=release, queued_first=run_queued) == 2
    assert (await lab.get(ME, queued.id)).status == "done"
    # The run read its own dates before the statistics read their first one.
    assert order.index("strategy done") > 0 and order[-1] == "date"
    assert len(released) > 20


# ------------------------------------------------------------------ the worker


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def rollback(self):
        return None


def patch_worker(monkeypatch, compute_stats, *, enabled=True):
    monkeypatch.setattr(worker, "session_factory", _Session)
    monkeypatch.setattr(worker, "PostgresQuantRepository", lambda session: object())
    monkeypatch.setattr(
        worker,
        "get_settings",
        lambda: SimpleNamespace(playbook_enabled=enabled, backtest_poll_seconds=0.005),
    )
    monkeypatch.setattr(worker, "compute_playbook_stats", compute_stats)


async def test_the_worker_drains_the_strategy_queue_between_dates(monkeypatch) -> None:
    waiting = [True, True, False]
    ran = []

    async def strategy() -> bool:
        ran.append(waiting.pop(0))
        return ran[-1]

    async def compute_stats(repository, *, cache, release, queued_first):
        assert cache is worker._market_cache
        await queued_first()
        return 0

    patch_worker(monkeypatch, compute_stats)
    monkeypatch.setattr(worker, "process_strategy_once", strategy)
    await worker.refresh_playbook_stats()
    assert ran == [True, True, False]


async def test_a_failure_is_only_logged_and_disabled_does_nothing(monkeypatch, caplog) -> None:
    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    patch_worker(monkeypatch, broken)
    with caplog.at_level(logging.ERROR):
        await worker.refresh_playbook_stats()
    assert "playbook statistics failed" in caplog.text
    caplog.clear()
    patch_worker(monkeypatch, broken, enabled=False)
    await worker.refresh_playbook_stats()
    assert not caplog.records


async def test_the_idle_strategy_loop_computes_after_warming(monkeypatch) -> None:
    calls = []

    async def strategy() -> bool:
        return False

    async def single() -> bool:
        return False

    async def warm() -> None:
        calls.append("warm")

    async def refresh() -> None:
        calls.append("stats")

    patch_worker(monkeypatch, None)
    monkeypatch.setattr(worker, "process_once", single)
    monkeypatch.setattr(worker, "process_strategy_once", strategy)
    monkeypatch.setattr(worker, "warm_strategy_market", warm)
    monkeypatch.setattr(worker, "refresh_playbook_stats", refresh)
    task = asyncio.create_task(worker.run_backtests_forever())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == ["warm", "stats"]
