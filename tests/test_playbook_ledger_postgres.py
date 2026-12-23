"""The live record stored in Postgres gives what the in-memory store gives.

Only the playbook's own tables are in Postgres; the market stays in memory. Skipped unless
``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_playbook_ledger import END, START, daily, run
from test_playbook_service import A, World, book

from quant_signal.application.playbook import PlaybookService
from quant_signal.application.playbook_ledger import PlaybookLedger, marker_id
from quant_signal.infrastructure.db.playbook_repository import PlaybookRepositoryMixin
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")


class StoredPlaybook(PlaybookRepositoryMixin, MemoryQuantRepository):
    """Playbook tables in Postgres, everything else in memory."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self.session = session


@pytest.fixture
def tag() -> str:
    return f"zz_{uuid4().hex}"


@pytest.fixture
async def session(tag) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as active:
        yield active
    async with factory() as cleanup:
        for table in ("playbook_days", "playbook_trades", "playbook_stats"):
            await cleanup.execute(
                text(f"DELETE FROM {table} WHERE rulebook_id IN (:tag, :marker)"),
                {"tag": tag, "marker": marker_id(tag)},
            )
        await cleanup.commit()
    await engine.dispose()


async def filled(tag: str, session: AsyncSession | None, market_up: bool) -> World:
    w = World(rulebook=book(id=tag), market_up=market_up)
    if session is not None:
        w.repo = StoredPlaybook(session)
        w.service = PlaybookService(w.repo, rulebooks=[w.book])
    await w.fill()
    # 1111 loses its place in December, so one trade also ends (and gets its baseline).
    for day in [d for d in w.sessions if d >= date(2026, 12, 7)]:
        await w.set_snapshot(day, {A: {"score": 1}})
    return w


async def rows(w: World) -> list[dict]:
    found, _ = await w.repo.list_playbook_trades(rulebook_id=w.book.id)
    return [trade.model_dump(mode="json", exclude={"id"}) for trade in found]


@pytest.mark.parametrize("market_up", [True, False])
async def test_the_stored_record_equals_the_one_in_memory(session, tag, market_up):
    stored, memory = [await filled(tag, where, market_up) for where in (session, None)]
    for w in (stored, memory):
        await daily(w, start=START, end=END)
    found = await rows(stored)
    assert found == await rows(memory)
    assert {row["state"] for row in found} == {"open", "closed"}
    assert all(row["baseline_pct"] is not None for row in found if row["state"] == "closed")

    marks = await stored.repo.list_playbook_days(marker_id(tag), 1)
    assert marks == await memory.repo.list_playbook_days(marker_id(tag), 1)
    assert not (await run(stored, END)).changed
    assert await rows(stored) == found

    record = await PlaybookLedger(stored.repo, rulebooks=[stored.book]).record(rulebook_id=tag)
    assert record.total == len(found) and record.summaries[0].closed >= 1
