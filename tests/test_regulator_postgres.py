"""Regulator-notice storage and a full poll cycle against a real PostgreSQL.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from regulator_support import FEED_URLS, NOW, fsc_transport, notice
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.regulator_feeds import RegulatorIngestService
from quant_signal.application.regulator_queries import RegulatorService
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.settings import Settings

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

SEEN = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)  # Fri 10:00 Taipei
AS_OF = date(2026, 12, 4)
CUTOFF = datetime(2026, 12, 4, 15, 59, 59, tzinfo=UTC)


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
        await session.execute(text("DELETE FROM regulator_notices WHERE source = 'fsc'"))
        await session.execute(text("DELETE FROM news_feed_state WHERE source LIKE 'fsc:%'"))
        await session.commit()


async def test_upsert_is_idempotent_and_keeps_the_first_seen_stamp(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        items = [notice("penalty", "ZZ1", seen=SEEN), notice("press", "ZZ2", seen=SEEN)]
        assert await repo.upsert_regulator_notices(items) == 2
        later = [i.model_copy(update={"first_seen_at": SEEN + timedelta(days=3)}) for i in items]
        assert await repo.upsert_regulator_notices(later) == 0
        rows, total = await repo.list_regulator_notices(as_of=AS_OF, cutoff=CUTOFF, limit=10)
        assert total == 2 and {r.first_seen_at for r in rows} == {SEEN}
        # the same id under another kind is another record
        assert await repo.upsert_regulator_notices([notice("press", "ZZ1", seen=SEEN)]) == 1


async def test_symbols_filter_and_a_stored_link_is_never_rewritten(sessions) -> None:
    code = f"ZZ{uuid4().hex[:5].upper()}"
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await repo.upsert_regulator_notices(
            [
                notice("penalty", "ZZ3", seen=SEEN, symbols=[f"{code}.TW"]),
                notice("penalty", "ZZ4", seen=SEEN),
            ]
        )

        async def hits(*symbols: str) -> list[str]:
            rows, _ = await repo.list_regulator_notices(
                as_of=AS_OF, cutoff=CUTOFF, symbols=list(symbols), limit=10
            )
            return [r.external_id for r in rows]

        assert await hits(f"{code}.TW") == ["Penalty:ZZ3"]
        assert await hits(f"{code}.TW", f"{code}.TWO") == ["Penalty:ZZ3"]
        assert await hits(f"{code}.TWO") == []
        # a later sighting changes nothing: no link is filled in, none rewritten
        await repo.upsert_regulator_notices(
            [
                notice("penalty", "ZZ4", seen=SEEN, symbols=[f"{code}.TWO"]),
                notice("penalty", "ZZ3", seen=SEEN, symbols=["ZZOTHER.TW"]),
            ]
        )
        assert await hits(f"{code}.TWO") == []
        assert await hits("ZZOTHER.TW") == []
        assert await hits(f"{code}.TW") == ["Penalty:ZZ3"]


async def test_a_link_made_after_as_of_is_hidden_and_a_rematch_overwrites(sessions) -> None:
    code = f"ZZ{uuid4().hex[:5].upper()}"
    late = SEEN + timedelta(days=5)
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        linked = notice("penalty", "ZZ10", seen=SEEN, symbols=[f"{code}.TW"])
        await repo.upsert_regulator_notices([linked, notice("penalty", "ZZ11", seen=SEEN)])
        titles = {"Penalty:ZZ10": "wrong", "Penalty:ZZ11": "right"}
        # the maintenance re-match: overwrite, so ZZ10 loses its link and ZZ11 gains one
        examined, changed = await repo.rematch_regulator_symbols(
            lambda n: [f"{code}.TWO"] if titles[n.external_id] == "right" else [], late
        )
        assert (examined, changed) == (2, 2)
        after = CUTOFF + timedelta(days=10)

        async def hits(symbol: str, cutoff: datetime) -> list[str]:
            rows, _ = await repo.list_regulator_notices(
                as_of=cutoff.date(), cutoff=cutoff, symbols=[symbol], limit=10
            )
            return [r.external_id for r in rows]

        assert await hits(f"{code}.TW", after) == []
        assert await hits(f"{code}.TWO", after) == ["Penalty:ZZ11"]
        # as of the day before the re-match the new link does not exist yet, but the row does
        assert await hits(f"{code}.TWO", CUTOFF) == []
        rows, total = await repo.list_regulator_notices(as_of=AS_OF, cutoff=CUTOFF, limit=10)
        assert total == 2 and all(r.symbols == [] for r in rows)
        assert await repo.rematch_regulator_symbols(lambda n: [], late) == (2, 1)


async def test_ties_follow_code_point_order_whatever_the_collation(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await repo.upsert_regulator_notices(
            [notice("penalty", key, "t", seen=SEEN) for key in ("a", "B", "_", "b")]
        )
        rows, _ = await repo.list_regulator_notices(as_of=AS_OF, cutoff=CUTOFF, limit=10)
        assert [r.external_id for r in rows] == [
            "Penalty:b",
            "Penalty:a",
            "Penalty:_",
            "Penalty:B",
        ]
        known = await repo.known_regulator_notices(
            [notice("penalty", "a", seen=SEEN), notice("penalty", "zz", seen=SEEN)]
        )
        assert known == {("fsc", "penalty", "Penalty:a")}


async def test_point_in_time_paging_and_counts(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await repo.upsert_regulator_notices(
            [
                notice("press", "ZZ5", day=date(2026, 12, 4), seen=SEEN),
                notice("press", "ZZ6", day=date(2026, 12, 3), seen=SEEN),
                notice("penalty", "ZZ7", day=date(2026, 12, 3), seen=SEEN),
                notice("announcement", "ZZ8", day=date(2026, 12, 4), seen=SEEN + timedelta(days=2)),
                notice("interpretation", "ZZ9", day=date(2026, 12, 9), seen=SEEN),
            ]
        )
        service = RegulatorService(repo)
        page = await service.notices(as_of=AS_OF, limit=2)
        # not yet held (ZZ8) and not yet published (ZZ9) are invisible
        assert page.total == 3 and [i.id for i in page.items] == [
            "press:News:ZZ5",
            "press:News:ZZ6",
        ]
        assert page.coverage_from == AS_OF and page.data_through == SEEN
        rest = await service.notices(as_of=AS_OF, limit=2, offset=2)
        assert [i.id for i in rest.items] == ["penalty:Penalty:ZZ7"]
        before = await service.notices(as_of=date(2026, 12, 3))
        assert before.total == 0 and before.notice
        later = await service.notices(as_of=date(2026, 12, 10), kind="interpretation")
        assert [i.id for i in later.items] == ["interpretation:NewsLaw:ZZ9"]
        daily = await service.daily(as_of=AS_OF, start=date(2026, 12, 3), end=AS_OF)
        assert [(d.date.isoformat(), d.press, d.penalty, d.total) for d in daily.days] == [
            ("2026-12-03", 1, 1, 2),
            ("2026-12-04", 1, 0, 1),
        ]
        assert daily.totals == {"press": 2, "announcement": 0, "penalty": 1, "interpretation": 0}


async def test_a_full_cycle_against_postgres_dedupes_and_keeps_its_own_state(sessions) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[PostgresQuantRepository]:
        async with sessions() as session:
            yield PostgresQuantRepository(session)

    async def no_sleep(_: float) -> None:
        return None

    transport = fsc_transport()
    service = RegulatorIngestService(
        scope, transport.provider(), Settings(_env_file=None), sleep=no_sleep
    )
    first = await service.run_cycle(NOW)
    assert (first.polled, first.parsed, first.stored) == (4, 13, 13)
    again = await service.run_cycle(NOW + timedelta(hours=4))
    assert (again.parsed, again.stored) == (13, 0)
    async with scope() as repo:
        states = {s.source: s for s in await repo.feed_states() if s.source.startswith("fsc:")}
        assert set(states) == {"fsc:press", "fsc:announcement", "fsc:penalty", "fsc:interpretation"}
        assert {s.requests_count for s in states.values()} == {2}
        assert {s.url for s in states.values()} == set(FEED_URLS.values())
        # the media coverage clock is not started by the regulator's polls
        assert await repo.news_feed_first_ok(NOW + timedelta(days=1)) is None
        rows, total = await repo.list_regulator_notices(
            as_of=date(2026, 12, 8), cutoff=NOW + timedelta(days=1), limit=50
        )
        assert total == 13 and {r.first_seen_at for r in rows} == {NOW}
