"""Crowd-layer storage against a real PostgreSQL: the same behaviour as the in-memory twin
(insert-once posts, observations as revisions, as-of reads, run log, block state, retention).

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.social_queries import CrowdService
from quant_signal.domain.social import SocialObservation, SocialPost, SocialRun
from quant_signal.infrastructure.db import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    async with factory() as session:
        await session.execute(text("DELETE FROM social_posts WHERE board = 'ZZtest'"))
        await session.execute(text("DELETE FROM social_runs WHERE slot LIKE '2031-%'"))
        await session.execute(text("DELETE FROM social_state"))
        await session.commit()
    await engine.dispose()


def post(post_id: str, day: date, seen: datetime, symbol: str, **extra) -> SocialPost:
    posted = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=2)
    values = {
        "post_id": post_id,
        "board": "ZZtest",
        "category": "標的",
        "title": "[標的] 2330 台積電",
        "posted_at": posted,
        "post_date": day,
        "symbols": [symbol],
        "fetch_key": "M.1.A.AAA",
        "first_seen_at": seen,
        "available_at": seen,
        "last_checked_at": seen,
    }
    return SocialPost(**{**values, **extra})


async def test_storage_revisions_as_of_reads_runs_and_retention(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:8].upper()}.TW"
    day = date(2031, 3, 3)
    seen = datetime(2031, 3, 3, 12, tzinfo=UTC)
    ids = [uuid4().hex[:16] for _ in range(3)]
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        posts = [post(ids[0], day, seen, symbol), post(ids[1], day, seen, symbol)]
        assert await repo.add_social_posts(posts) == 2
        # a known post is never rewritten: a second insert changes nothing and counts nothing
        again = post(ids[0], day, seen + timedelta(days=3), symbol, title="[標的] changed")
        assert await repo.add_social_posts([again, post(ids[2], day, seen, symbol)]) == 1
        assert await repo.social_known_post_ids([*ids, "nope"]) == set(ids)

        obs = [
            SocialObservation(post_id=ids[0], available_at=seen, net_pushes=5),
            SocialObservation(
                post_id=ids[0],
                available_at=seen + timedelta(hours=1),
                pushes=10,
                boos=2,
                arrows=3,
            ),
            SocialObservation(post_id=ids[0], available_at=seen + timedelta(hours=2), net_pushes=9),
            SocialObservation(
                post_id=ids[0],
                available_at=seen + timedelta(days=1),
                pushes=40,
                boos=8,
                arrows=9,
            ),
        ]
        assert await repo.add_social_observations(obs) == 4
        assert await repo.add_social_observations(obs) == 0  # idempotent
        latest = (await repo.social_latest([ids[0]]))[ids[0]]
        assert (latest.net_pushes, latest.pushes, latest.boos) == (9, 40, 8)
        assert latest.counts_at == seen + timedelta(days=1)

        cutoff = seen + timedelta(hours=3)
        views = await repo.social_post_views(day, day, cutoff, symbol)
        by_id = {view.post_id: view for view in views}
        assert set(by_id) == set(ids)  # the third post was first seen at the same time
        # counts fetched tomorrow do not change today's view; the index score keeps updating
        assert (by_id[ids[0]].pushes, by_id[ids[0]].boos) == (10, 2)
        assert by_id[ids[0]].net_pushes == 9 and by_id[ids[1]].pushes is None
        assert by_id[ids[0]].symbols == [symbol] and by_id[ids[0]].category == "標的"
        before = await repo.social_post_views(day, day, seen - timedelta(minutes=1), symbol)
        assert before == []  # not yet known
        other = await repo.social_post_views(day, day, cutoff, "NOPE.TW")
        assert other == []

        candidates = await repo.social_push_candidates(seen - timedelta(days=1))
        mine = {c.post_id: c for c in candidates if c.post_id in ids}
        assert set(mine) == set(ids) and mine[ids[0]].counts_at is not None
        assert mine[ids[1]].counts_at is None

        run = SocialRun(
            slot="2031-03-03@18:10",
            started_at=seen,
            finished_at=seen + timedelta(minutes=2),
            ok=True,
            pages=3,
            new_posts=2,
            matched=2,
            requests=12,
        )
        await repo.record_social_run(run)
        await repo.record_social_run(run)  # same key: ignored
        runs = await repo.social_runs(seen - timedelta(days=1), seen + timedelta(days=1))
        assert [(r.slot, r.requests) for r in runs if r.slot.startswith("2031-")] == [
            ("2031-03-03@18:10", 12)
        ]
        last = await repo.social_last_run(ok_only=True)
        assert last is not None and last.finished_at >= run.finished_at

        assert await repo.social_blocked_until() is None
        until = seen + timedelta(hours=12)
        await repo.set_social_blocked_until(until, seen)
        await repo.set_social_blocked_until(until + timedelta(hours=1), seen)  # an upsert
        assert await repo.social_blocked_until() == until + timedelta(hours=1)
        await repo.set_social_blocked_until(None, seen)
        assert await repo.social_blocked_until() is None

        far = seen + timedelta(days=40)
        cleared = await repo.purge_social_text(far - timedelta(days=30), far - timedelta(days=3))
        assert cleared >= 3
        kept = await repo.social_post_views(day, day, far, symbol)
        assert len(kept) == 3 and {v.post_id: v.pushes for v in kept}[ids[0]] == 40
        assert await repo.social_push_candidates(seen - timedelta(days=1)) == [] or all(
            c.post_id not in ids
            for c in await repo.social_push_candidates(seen - timedelta(days=1))
        )
        row = (
            await session.execute(
                text("SELECT title, fetch_key FROM social_posts WHERE post_id = :p"), {"p": ids[0]}
            )
        ).one()
        assert tuple(row) == (None, None)


async def test_service_reads_the_same_numbers_from_postgres(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:8].upper()}.TW"
    day = date(2031, 3, 4)
    seen = datetime(2031, 3, 4, 12, tzinfo=UTC)
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        ids = [uuid4().hex[:16] for _ in range(2)]
        await repo.add_social_posts(
            [post(ids[0], day, seen, symbol), post(ids[1], day, seen, symbol)]
        )
        await repo.add_social_observations(
            [
                SocialObservation(post_id=i, available_at=seen, pushes=6, boos=2, arrows=1)
                for i in ids
            ]
        )
        crowd = await CrowdService(repo).stock(symbol, as_of=day)
        assert (crowd.today.posts, crowd.today.pushes, crowd.today.boos) == (2, 12, 4)
        assert crowd.categories == {"標的": 2} and crowd.mood.label == "推多於噓"


async def test_views_carry_the_post_time_and_the_first_successful_run(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:8].upper()}.TW"
    day = date(2031, 3, 5)
    seen = datetime(2031, 3, 5, 12, tzinfo=UTC)
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await repo.add_social_posts([post(uuid4().hex[:16], day, seen, symbol)])
        [view] = await repo.social_post_views(day, day, seen, symbol)
        assert view.posted_at == datetime(2031, 3, 5, 2, tzinfo=UTC)
        for hours, ok in ((1, False), (2, True), (30, True)):
            await repo.record_social_run(
                SocialRun(
                    slot=f"2031-03-05@{hours:02d}:00"[:16],
                    started_at=seen + timedelta(hours=hours),
                    finished_at=seen + timedelta(hours=hours, minutes=1),
                    ok=ok,
                )
            )
        first = await repo.social_first_ok_run(seen + timedelta(days=5))
        assert first == seen + timedelta(hours=2, minutes=1)
        assert await repo.social_first_ok_run(seen + timedelta(hours=1, minutes=30)) is None
