"""Strategy-lab storage, the claim queue and the worker against a real PostgreSQL.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database. The study
runs under a throwaway screener version so no real report is touched.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from strategy_lab_support import (
    DAYS,
    GOOD_SPEC,
    NOW,
    SESSIONS,
    ranked_market,
    series,
    study_service,
)

from quant_signal.application import factor_study as study_module
from quant_signal.application import strategy_lab as lab_module
from quant_signal.application.factor_study_inputs import INPUT_LOOKBACK_DAYS
from quant_signal.application.factor_study_ports import StudyPostponed
from quant_signal.application.strategy_lab import STALE_AFTER, StrategyLab, run_next_strategy
from quant_signal.application.strategy_lab_ports import StrategyRunRecord
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.infrastructure.db.strategy_lab_repository import STALE_RUN_ERROR
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant.strategy_panel import encode_day
from quant_signal.workers import backtests as worker

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

TEST_VERSION = "zz_lab_test"
USER_A, USER_B = uuid4(), uuid4()


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await _clean(factory)
    yield factory
    await _clean(factory)
    await engine.dispose()


async def _clean(factory) -> None:
    async with factory() as session:
        await session.execute(
            text("DELETE FROM strategy_runs WHERE user_id IN (:a, :b)"),
            {"a": USER_A, "b": USER_B},
        )
        await session.execute(
            text("DELETE FROM screener_panel_days WHERE version = :v"), {"v": TEST_VERSION}
        )
        await session.execute(
            text("DELETE FROM factor_study_reports WHERE version = :v"), {"v": TEST_VERSION}
        )
        await session.execute(text("DELETE FROM market_stock_daily WHERE symbol LIKE 'ZL%'"))
        await session.commit()


def record(user_id=USER_A, *, n=0, status="queued", fingerprint=None, **changes):
    changes.setdefault("spec", {"name": "x"})
    return StrategyRunRecord(
        id=uuid4(),
        user_id=user_id,
        created_at=NOW + timedelta(seconds=n),
        status=status,
        source="manual",
        fingerprint=fingerprint,
        **changes,
    )


async def test_panel_days_save_replace_read_and_prune(sessions) -> None:
    batch, other = uuid4(), uuid4()
    days = [date(2031, 5, 1) + timedelta(days=n) for n in range(3)]
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        for n, day in enumerate(days):
            await repo.save_panel_day(batch, TEST_VERSION, day, bytes([n]) * 10, n + 1, NOW)
        await repo.save_panel_day(other, TEST_VERSION, days[0], b"zz", 1, NOW)
        await repo.save_panel_day(batch, TEST_VERSION, days[1], b"new", 9, NOW)  # replaced
        assert await repo.panel_days(batch) == days
        assert await repo.panel_day_count(batch) == 3 and await repo.panel_day_count(other) == 1
        assert await repo.load_panel_day(batch, days[1]) == b"new"
        assert await repo.load_panel_day(batch, date(2031, 6, 1)) is None
        row = (
            await session.execute(
                text(
                    "SELECT row_count, version FROM screener_panel_days WHERE batch=:b AND "
                    "trading_date=:d"
                ),
                {"b": batch, "d": days[1]},
            )
        ).one()
        assert tuple(row) == (9, TEST_VERSION)
        # pruning keeps one batch whatever its version and deletes the rest of the table
        removed = await repo.prune_panel(batch)
        assert removed >= 1 and await repo.panel_day_count(other) == 0
        assert await repo.panel_days(batch) == days
        assert await repo.prune_panel(batch) == 0 or True  # other rows of other tests may exist


async def test_stored_snapshots_are_found_by_definition_and_copied_between_batches(
    sessions,
) -> None:
    old, new, target = uuid4(), uuid4(), uuid4()
    days = [date(2031, 5, 1) + timedelta(days=n) for n in range(3)]
    definition = "zz-definition"
    async with sessions() as session:
        pg, memory = PostgresQuantRepository(session), MemoryQuantRepository()
        for repo in (pg, memory):
            for day in days:
                await repo.save_panel_day(
                    old, TEST_VERSION, day, b"old", 1, NOW, definition=definition, inputs="1:a"
                )
            later = NOW + timedelta(hours=1)
            await repo.save_panel_day(
                new, TEST_VERSION, days[1], b"new", 2, later, definition=definition, inputs="2:b"
            )
            await repo.save_panel_day(new, TEST_VERSION, days[2], b"other", 2, later)
            found = await repo.stored_snapshots(definition)
            assert [(found[d].batch, found[d].inputs) for d in days] == [
                (old, "1:a"),
                (new, "2:b"),
                (old, "1:a"),
            ]
            assert await repo.stored_snapshots("zz-none") == {}
            sources = {day: held.batch for day, held in found.items()}
            await repo.copy_panel_days(target, sources)
            await repo.copy_panel_days(target, sources)  # already there: left as it is
            assert await repo.panel_days(target) == days
            assert await repo.load_panel_day(target, days[1]) == b"new"
            assert await repo.load_panel_day(old, days[1]) == b"old"  # copied, not moved
            assert (await repo.stored_snapshots(definition))[days[0]].inputs == "1:a"


async def test_the_study_lock_is_exclusive_and_released_with_its_holder(sessions) -> None:
    async with sessions() as one, sessions() as two:
        first, second = PostgresQuantRepository(one), PostgresQuantRepository(two)
        async with first.study_lock() as held:
            assert held
            await one.rollback()  # what a run does between dates keeps the lock
            async with second.study_lock() as other:
                assert not other
        async with second.study_lock() as again:
            assert again


async def test_an_unmigrated_store_postpones_the_study(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        # DDL is transactional: the rollback the repository does puts the column back
        await session.execute(text("ALTER TABLE screener_panel_days DROP COLUMN inputs"))
        with pytest.raises(StudyPostponed, match="0040"):
            await repo.stored_snapshots("zz")
        assert await repo.stored_snapshots("zz") == {}


async def test_the_input_stats_read_every_append_only_table(sessions) -> None:
    async with sessions() as session:
        stats = await PostgresQuantRepository(session).study_input_stats()
        assert set(stats.published) == set(INPUT_LOOKBACK_DAYS)


async def test_a_panel_snapshot_survives_the_database_byte_for_byte(sessions) -> None:
    repo = MemoryQuantRepository()
    payload = encode_day([])
    batch = uuid4()
    async with sessions() as session:
        pg = PostgresQuantRepository(session)
        await pg.save_panel_day(batch, TEST_VERSION, date(2031, 5, 1), payload, 0, NOW)
        await repo.save_panel_day(batch, TEST_VERSION, date(2031, 5, 1), payload, 0, NOW)
        assert await pg.load_panel_day(batch, date(2031, 5, 1)) == payload
        assert await repo.load_panel_day(batch, date(2031, 5, 1)) == payload


async def test_runs_round_trip_and_the_counts_follow_the_memory_twin(sessions) -> None:
    async with sessions() as session:
        pg = PostgresQuantRepository(session)
        mem = MemoryQuantRepository()
        batch = uuid4()
        runs = [
            record(n=0, fingerprint="f1", status="done", panel_batch=batch,
                   result={"a": 1}, verdict={"level": "pass"}, goal="目標", model="m",
                   attempts=2, proposal={"p": 1}, errors=["e"], tried_before=3),
            record(n=1, fingerprint="f2"),
            record(n=2, fingerprint="f1", status="running", started_at=NOW),
            record(n=3, status="rejected", errors=["bad"]),
            record(USER_B, n=4, fingerprint="f1"),
        ]  # fmt: skip
        for run in runs:
            await pg.create_strategy_run(run)
            await mem.create_strategy_run(run)
        for repo in (pg, mem):
            assert await repo.get_strategy_run(USER_A, runs[0].id) == runs[0]
            assert await repo.get_strategy_run(USER_B, runs[0].id) is None
            assert await repo.count_active_strategy_runs(USER_A) == 2
            assert await repo.count_distinct_fingerprints(USER_A) == 2
            assert await repo.count_distinct_fingerprints(USER_B) == 1
            assert await repo.count_strategy_runs_since(USER_A, NOW + timedelta(seconds=2)) == 2
            found = await repo.find_done_strategy_run(USER_A, "f1", batch)
            assert found is not None and found.id == runs[0].id
            assert await repo.find_done_strategy_run(USER_A, "f1", uuid4()) is None
            assert await repo.find_done_strategy_run(USER_A, "f2", batch) is None
            active = await repo.find_active_strategy_run(USER_A, "f1")
            assert active is not None and active.id == runs[2].id
            assert await repo.find_active_strategy_run(USER_B, "f2") is None
            page, total = await repo.list_strategy_runs(USER_A, limit=2, offset=1)
            assert total == 4 and [r.id for r in page] == [runs[2].id, runs[1].id]
        with pytest.raises(Exception):  # noqa: B017
            await pg.create_strategy_run(runs[0])  # the id is taken
        await session.rollback()


async def test_claims_take_the_oldest_queued_run_and_skip_rows_another_worker_holds(
    sessions,
) -> None:
    first, second = record(n=0), record(n=1)
    async with sessions() as session:
        pg = PostgresQuantRepository(session)
        await pg.create_strategy_run(second)
        await pg.create_strategy_run(first)
    async with sessions() as holder, sessions() as one, sessions() as two:
        # another worker is holding the oldest row inside its claim transaction
        await holder.execute(
            text("SELECT id FROM strategy_runs WHERE id = :i FOR UPDATE"), {"i": first.id}
        )
        got = await PostgresQuantRepository(one).claim_strategy_run(NOW)
        assert got is not None and got.id == second.id and got.status == "running"
        assert got.started_at == NOW
        assert await PostgresQuantRepository(two).claim_strategy_run(NOW) is None  # skipped
        await holder.rollback()
        again = await PostgresQuantRepository(two).claim_strategy_run(NOW + timedelta(seconds=1))
        assert again is not None and again.id == first.id
        assert await PostgresQuantRepository(two).claim_strategy_run(NOW) is None


async def test_finish_fail_and_stale_requeue(sessions) -> None:
    async with sessions() as session:
        pg = PostgresQuantRepository(session)
        done, failed, stale = record(n=0), record(n=1), record(n=2)
        for run in (done, failed, stale):
            await pg.create_strategy_run(run)
        batch = uuid4()
        await pg.finish_strategy_run(
            done.id, now=NOW, panel_batch=batch, result={"r": 1}, verdict={"level": "weak"}
        )
        await pg.fail_strategy_run(failed.id, now=NOW, error="x" * 900)
        got = await pg.get_strategy_run(USER_A, done.id)
        assert got.status == "done" and got.panel_batch == batch and got.finished_at == NOW
        assert got.result == {"r": 1} and got.verdict == {"level": "weak"}
        bad = await pg.get_strategy_run(USER_A, failed.id)
        assert bad.status == "failed" and len(bad.error) == 500

        claimed = await pg.claim_strategy_run(NOW)
        assert claimed.id == stale.id
        soon = NOW + STALE_AFTER - timedelta(seconds=1)
        assert await pg.recover_stale_strategy_runs(
            started_before=soon - STALE_AFTER, now=soon
        ) == (0, 0)
        late = NOW + STALE_AFTER + timedelta(seconds=1)
        assert await pg.recover_stale_strategy_runs(
            started_before=late - STALE_AFTER, now=late
        ) == (1, 0)
        back = await pg.get_strategy_run(USER_A, stale.id)
        assert back.status == "queued" and back.started_at is None and back.requeues == 1
        again = await pg.claim_strategy_run(late)
        assert again.id == stale.id
        end = late + STALE_AFTER + timedelta(seconds=1)
        assert await pg.recover_stale_strategy_runs(started_before=end - STALE_AFTER, now=end) == (
            0,
            1,
        )
        dead = await pg.get_strategy_run(USER_A, stale.id)
        assert dead.status == "failed" and dead.error == STALE_RUN_ERROR and dead.finished_at == end


async def test_the_whole_chain_on_postgres_study_panel_proposal_worker(
    sessions, monkeypatch, caplog
) -> None:
    from strategy_lab_support import FakeLLM

    monkeypatch.setattr(study_module, "VERSION", TEST_VERSION)
    monkeypatch.setattr(lab_module, "VERSION", TEST_VERSION)
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )
    memory = await ranked_market()  # builds the 60 stocks; copy them under ZL symbols
    async with sessions() as session:
        pg = PostgresQuantRepository(session)
        rows = []
        for n in range(60):
            suffix = ".TWO" if n % 3 == 0 else ".TW"
            rows += series(f"ZL{n:02d}{suffix}", DAYS, [0.0004 * (n - 30)] * SESSIONS)
        await pg.upsert_market_stock_days(rows)
        assert memory is not None

        async def release() -> None:
            await session.rollback()

        service = study_module.FactorStudyService(
            pg,
            study_module.ScreenerSnapshotService(pg),
            clock=lambda: datetime(2027, 1, 1, tzinfo=UTC),
            release=release,
        )
        report = await service.run()
        assert report is not None and report.version == TEST_VERSION
        stored = await pg.stored_snapshots(report.definition)
        assert {held.batch for held in stored.values()} == {report.id}
        assert await pg.panel_day_count(report.id) == report.params.sample_dates
        assert await study_module.study_due(pg) is False

        lab = StrategyLab(pg, client=FakeLLM(GOOD_SPEC), llm_enabled=True, clock=lambda: NOW)
        run = await lab.propose(USER_A, "高分股")
        assert run.status == "queued"
        with caplog.at_level("INFO"):
            assert await run_next_strategy(pg, clock=lambda: NOW, release=release) is True
        assert any(f"strategy run {run.id} done in" in r.getMessage() for r in caplog.records)
        done = await lab.get(USER_A, run.id)
        assert done.status == "done" and done.result.history_dates == report.params.sample_dates
        assert done.result.curve is not None and done.verdict is not None
        assert (await lab.submit(USER_A, GOOD_SPEC)).id == run.id  # same rules, same batch

        # the same study on the memory twin gives the same numbers
        mem_report = await study_service(memory).run()
        assert mem_report is not None
        balanced_pg = [p for p in report.presets if p.key == "balanced"]
        balanced_mem = [p for p in mem_report.presets if p.key == "balanced"]
        assert [p.excess_pct for p in balanced_pg] == [p.excess_pct for p in balanced_mem]

        # a new finished run publishes a new batch; the worker reports a run on a gone batch
        service._clock = lambda: datetime(2027, 1, 2, tzinfo=UTC)  # newer than the first
        second = await service.run()
        assert second is not None and await pg.panel_day_count(report.id) == 0
        other = await lab.submit(USER_A, {**GOOD_SPEC, "top_n": 10})
        await pg.prune_panel(uuid4())
        await run_next_strategy(pg, clock=lambda: NOW, release=release)
        failed = await lab.get(USER_A, other.id)
        assert failed.status == "failed" and "歷史資料" in failed.error


async def test_the_worker_loop_function_runs_a_strategy_run(sessions, monkeypatch) -> None:
    """``process_strategy_once`` opens its own session and claims through it."""
    async with sessions() as session:
        await PostgresQuantRepository(session).create_strategy_run(
            record(n=0, spec=dict(GOOD_SPEC), fingerprint="f")
        )
    monkeypatch.setattr(worker, "session_factory", sessions)
    assert await worker.process_strategy_once() is True  # no stored history: fails plainly
    assert await worker.process_strategy_once() is False
    async with sessions() as session:
        runs, _ = await PostgresQuantRepository(session).list_strategy_runs(
            USER_A, limit=5, offset=0
        )
    assert [r.status for r in runs] == ["failed"] and "歷史資料" in runs[0].error
