"""AI advice storage against a real PostgreSQL: the same behaviour as the in-memory twin.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.advice_recorder import AdviceRecorder
from quant_signal.domain.advice import AdviceOutcome, AdviceRecord
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

MODEL = "zz-advice-test"
T0 = datetime(2031, 3, 1, 4, 0, tzinfo=UTC)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    async with factory() as session:
        await session.execute(text("DELETE FROM ai_advice WHERE model = :m"), {"m": MODEL})
        await session.commit()
    await engine.dispose()


def advice(n: int, **extra) -> AdviceRecord:
    values = {
        "id": uuid4(),
        "kind": "guide",
        "symbol": "2330",
        "name": "台積電",
        "as_of": date(2031, 3, 3),
        "created_at": T0 + timedelta(minutes=n),
        "model": MODEL,
        "prompt_version": "v-test",
        "stance": "bullish",
        "headline": "標題",
        "text": "內容",
        "evidence": {"a": [1, 2, 3]},
        "evidence_bytes": 17,
        **extra,
    }
    return AdviceRecord(**values)


def outcome(advice_id, horizon: int, *, final: bool, return_pct: float = 1.5) -> AdviceOutcome:
    return AdviceOutcome(
        advice_id=advice_id,
        horizon=horizon,
        final=final,
        sessions=horizon if final else 2,
        entry_date=date(2031, 3, 3),
        entry_close=100.0,
        last_date=date(2031, 3, 7),
        last_close=101.5,
        return_pct=return_pct,
        benchmark_return_pct=0.5,
        excess_pct=1.0,
        max_gain_pct=3.0,
        max_drawdown_pct=-2.0,
        hit_stop=False,
        hit_target=None,
        first_hit=None,
        hit_date=None,
        corporate_action=False,
        evaluated_at=T0,
    )


async def scenario(repo) -> dict:
    """The same operations on any repository; returns what was observed."""
    first = advice(1)
    second = advice(2, kind="debate", symbol="2317", as_of=date(2031, 3, 5), stance=None)
    third = advice(3, stop_loss=90.0, take_profit=120.0, as_of=date(2031, 2, 1))
    for record in (first, second, third):
        await repo.save_advice(record)
    seen: dict = {}

    with pytest.raises(ValueError):
        await repo.save_advice(first)
    stored = await repo.get_advice(first.id)
    seen["get"] = stored.model_dump() if stored else None
    assert await repo.get_advice(uuid4()) is None

    page, total = await repo.list_advice(limit=2)
    seen["page"] = ([r.id for r in page], total, [r.evidence for r in page])
    assert [r.id for r in page] == [third.id, second.id]
    assert total == 3 and all(r.evidence is None and r.evidence_bytes == 17 for r in page)
    page, total = await repo.list_advice(limit=2, offset=2)
    assert [r.id for r in page] == [first.id] and total == 3
    page, total = await repo.list_advice(kind="debate", limit=10)
    assert [r.id for r in page] == [second.id] and total == 1
    page, total = await repo.list_advice(symbol="2330", since=date(2031, 3, 1), limit=10)
    assert [r.id for r in page] == [first.id] and total == 1
    lower = advice(4, symbol="00878b")
    await repo.save_advice(lower)
    page, total = await repo.list_advice(symbol="00878B", limit=10)
    assert [r.id for r in page] == [lower.id] and total == 1

    waiting = await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=10)
    seen["waiting"] = [r.id for r in waiting]
    assert [r.id for r in waiting] == [third.id, first.id, lower.id, second.id]
    assert all(r.evidence is None for r in waiting)
    assert len(await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=2)) == 2

    await repo.set_advice_reference_close(first.id, 123.5)
    await repo.set_advice_reference_close(uuid4(), 1.0)  # unknown id: nothing happens
    assert (await repo.get_advice(first.id)).reference_close == 123.5  # type: ignore[union-attr]

    with pytest.raises(ValueError):
        await repo.upsert_advice_outcomes([outcome(uuid4(), 5, final=True)])
    await repo.upsert_advice_outcomes([outcome(first.id, 5, final=False)])
    await repo.upsert_advice_outcomes(
        [outcome(first.id, 5, final=False, return_pct=2.0), outcome(first.id, 20, final=False)]
    )
    rows = await repo.list_advice_outcomes([first.id])
    assert [(o.horizon, o.final, o.return_pct) for o in rows] == [(5, False, 2.0), (20, False, 1.5)]
    await repo.upsert_advice_outcomes([outcome(first.id, 5, final=True, return_pct=3.0)])
    await repo.upsert_advice_outcomes([outcome(first.id, 5, final=False, return_pct=9.0)])
    # inside one batch a later non-final row does not displace a final one either
    await repo.upsert_advice_outcomes(
        [outcome(second.id, 5, final=True), outcome(second.id, 5, final=False, return_pct=7.0)]
    )
    rows = await repo.list_advice_outcomes([first.id, second.id])
    seen["outcomes"] = [(o.horizon, o.final, o.return_pct) for o in rows]
    by_key = {(o.advice_id, o.horizon): o for o in rows}
    assert (by_key[(first.id, 5)].final, by_key[(first.id, 5)].return_pct) == (True, 3.0)
    assert by_key[(second.id, 5)].return_pct == 1.5

    # all three horizons final: the record no longer waits
    await repo.upsert_advice_outcomes([outcome(first.id, h, final=True) for h in (5, 20, 60)])
    waiting = await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=10)
    assert first.id not in [r.id for r in waiting]
    assert len(await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=10)) == 2

    # column limits as the database enforces them: a symbol may be as long as the API allows
    await repo.save_advice(advice(5, symbol="X" * 32, as_of=date(2031, 1, 1)))
    with pytest.raises((ValueError, DBAPIError)):  # memory twin raises ValueError
        await repo.save_advice(advice(6, symbol="X" * 33))

    # the awaiting queue: ``since`` and the keyset cursor, ties broken by id
    later = date(2031, 4, 1)
    ties = sorted(
        (advice(7, as_of=later), advice(7, as_of=later), advice(8, as_of=later)),
        key=lambda r: (r.created_at, str(r.id)),
    )
    for record in ties:
        await repo.save_advice(record)
    waiting = await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=10, since=later)
    seen["since"] = [r.id for r in waiting]
    assert [r.id for r in waiting] == [r.id for r in ties]
    cursor = (ties[0].as_of, ties[0].created_at, ties[0].id)
    waiting = await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=10, after=cursor)
    assert [r.id for r in waiting] == [r.id for r in ties[1:]]
    waiting = await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=1, after=cursor)
    assert [r.id for r in waiting] == [ties[1].id]
    return seen


async def test_postgres_matches_memory(sessions) -> None:
    memory = await scenario(MemoryQuantRepository())
    async with sessions() as session:
        postgres = await scenario(PostgresQuantRepository(session))
    # ids differ per run: compare shapes and values, not identities
    assert memory["get"]["evidence"] == postgres["get"]["evidence"] == {"a": [1, 2, 3]}
    assert memory["page"][1:] == postgres["page"][1:]
    assert sorted(memory["outcomes"]) == sorted(postgres["outcomes"])
    assert len(memory["since"]) == len(postgres["since"]) == 3


async def owner_scenario(repo, me, other) -> list:
    """Owner-only kinds in ``list_advice`` on any repository; returns what was observed."""
    guide = advice(1, user_id=other)
    mine = advice(2, kind="proposal", user_id=me)
    theirs = advice(3, kind="proposal", user_id=other)
    orphan = advice(4, kind="proposal", user_id=None)
    for record in (guide, mine, theirs, orphan):
        await repo.save_advice(record)
    names = {guide.id: "guide", mine.id: "mine", theirs.id: "theirs", orphan.id: "orphan"}
    seen = []
    for viewer in (me, other, None):
        page, total = await repo.list_advice(
            limit=10, owner_only_kinds=("proposal",), viewer_id=viewer
        )
        seen.append((sorted(names[r.id] for r in page), total))
    page, total = await repo.list_advice(
        kind="proposal", limit=1, owner_only_kinds=("proposal",), viewer_id=me
    )
    seen.append(([names[r.id] for r in page], total))
    return seen


async def _add_user(session, user_id) -> None:
    await session.execute(
        text(
            "INSERT INTO users (id, google_sub, email, is_active) "
            "VALUES (:id, :sub, :email, true)"
        ),
        {"id": user_id, "sub": f"zz-{user_id}"[:64], "email": f"{user_id}@example.test"},
    )
    await session.commit()


async def _drop_users(session, *user_ids) -> None:
    for user_id in user_ids:
        await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    await session.commit()


async def test_owner_only_kinds_match_memory(sessions) -> None:
    me, other = uuid4(), uuid4()
    memory = await owner_scenario(MemoryQuantRepository(), me, other)
    async with sessions() as session:
        await _add_user(session, me)
        await _add_user(session, other)
        try:
            postgres = await owner_scenario(PostgresQuantRepository(session), me, other)
        finally:
            await session.execute(text("DELETE FROM ai_advice WHERE model = :m"), {"m": MODEL})
            await _drop_users(session, me, other)
    assert memory == postgres == [
        (["guide", "mine"], 2),
        (["guide", "theirs"], 2),
        (["guide"], 1),  # no viewer: no proposals, not even the one without a user
        (["mine"], 1),
    ]


async def test_a_save_after_a_failed_statement_works(sessions) -> None:
    async with sessions() as session:
        with pytest.raises(DBAPIError):
            await session.execute(text("SELECT 1 / 0"))  # the transaction is now aborted
        repo = PostgresQuantRepository(session)
        record = advice(1)

        await repo.save_advice(record)

        assert await repo.get_advice(record.id) is not None
    async with sessions() as fresh:  # committed, not just visible in the same session
        assert await PostgresQuantRepository(fresh).get_advice(record.id) is not None


async def test_a_failed_save_leaves_the_session_usable(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        with pytest.raises(DBAPIError):
            await repo.save_advice(advice(1, symbol="X" * 33))  # too long for the column

        record = advice(2)
        await repo.save_advice(record)
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
        assert await repo.get_advice(record.id) is not None


async def test_a_failed_recorder_read_does_not_cost_the_record(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)

        async def failing_read(*args, **kwargs):
            await session.execute(text("SELECT 1 / 0"))  # aborts the request's transaction

        repo.list_market_stock_rows = failing_read  # type: ignore[method-assign]
        advice_id = await AdviceRecorder(repo).record_guide_text(
            symbol="2330", as_of=date(2031, 3, 3), model=MODEL, text="x", payload={}
        )

        assert advice_id is not None
        stored = await repo.get_advice(advice_id)
        assert stored is not None and stored.name == ""


async def test_deleting_the_user_keeps_the_advice(sessions) -> None:
    async with sessions() as session:
        user_id = uuid4()
        await session.execute(
            text(
                "INSERT INTO users (id, google_sub, email, is_active) "
                "VALUES (:id, :sub, :email, true)"
            ),
            {"id": user_id, "sub": f"zz-{user_id}"[:64], "email": f"{user_id}@example.test"},
        )
        await session.commit()
        repo = PostgresQuantRepository(session)
        record = advice(1, user_id=user_id)
        await repo.save_advice(record)
        await repo.upsert_advice_outcomes([outcome(record.id, 5, final=True)])
        await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        await session.commit()
        kept = await repo.get_advice(record.id)
        assert kept is not None and kept.user_id is None
        await session.execute(text("DELETE FROM ai_advice WHERE id = :id"), {"id": record.id})
        await session.commit()
        assert await repo.list_advice_outcomes([record.id]) == []
