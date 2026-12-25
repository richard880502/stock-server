"""What keeps the 規則追蹤帳戶 from ordering twice, on real Postgres. Skipped unless
``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from decimal import Decimal
from uuid import uuid4

import pytest
from paper_support import FRI, THU, at
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.domain.paper import PaperAccountRecord, PaperOrderRecord
from quant_signal.infrastructure.db.models import UserRow
from quant_signal.infrastructure.db.repository import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    async with factory() as session:
        await session.execute(text("DELETE FROM users WHERE google_sub LIKE 'zz-mirror-%'"))
        await session.commit()
    await engine.dispose()


async def test_the_mirror_lock_is_exclusive_and_outlives_commits(sessions) -> None:
    async with sessions() as one, sessions() as two:
        first, second = PostgresQuantRepository(one), PostgresQuantRepository(two)
        async with first.playbook_mirror_lock() as held:
            assert held
            await one.commit()
            await one.rollback()
            async with second.playbook_mirror_lock() as other:
                assert not other
        async with second.playbook_mirror_lock() as again:
            assert again


async def test_a_mirror_key_gets_one_order(sessions) -> None:
    user_id = uuid4()
    async with sessions() as session:
        session.add(UserRow(id=user_id, google_sub=f"zz-mirror-{uuid4().hex}", email="zz@x.com"))
        await session.commit()
        repo = PostgresQuantRepository(session)
        account = PaperAccountRecord(
            user_id=user_id, name="t", initial_cash=1_000_000, created_at=at(THU, 8)
        )
        assert await repo.create_paper_account(account, max_accounts=3) == "created"

        def order(source, note="playbook:x:buy:1:odd") -> PaperOrderRecord:
            return PaperOrderRecord(
                account_id=account.id,
                symbol="2330.TW",
                name="t",
                side="buy",
                order_type="limit",
                limit_price=Decimal("100"),
                lots=0,
                shares=5,
                unit="odd",
                source=source,
                note=note,
                session_date=FRI,
                created_at=at(THU, 20),
                updated_at=at(THU, 20),
            )

        placed = order("playbook")
        await repo.add_paper_order(placed)
        with pytest.raises(IntegrityError):
            await repo.add_paper_order(order("playbook"))
        await repo.discard_paper_changes()
        # Users may write the same note on as many orders as they like.
        await repo.add_paper_order(order("manual"))
        await repo.add_paper_order(order("manual"))
        found = await repo.find_paper_order_by_note(account.id, 0, placed.note)
        assert found is not None
