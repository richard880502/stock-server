"""The same-day sellability rule on real Postgres: placement checks of both units under the
account lock, concurrent lot + odd sells against the same shares, ``odd_available_shares``
and the stored fill unit driving the day-trade tax. Skipped unless
``QUANT_TEST_DATABASE_URL`` points at a database migrated to head."""

from __future__ import annotations

import asyncio

import test_paper_odd_lots_pg as odd_pg
from paper_support import FRI, THU, at
from test_paper_odd_lots_pg import D, give, lot_sell, new_account, odd_sell, place, service_on

from quant_signal.application.paper_jobs import PaperJobs, TickStats
from quant_signal.infrastructure.db.repository import PostgresQuantRepository
from quant_signal.quant.paper_matching import Match

pytestmark = odd_pg.pytestmark
sessions = odd_pg.sessions  # the fixture: a session factory on QUANT_TEST_DATABASE_URL


async def working(sessions, account):
    async with sessions() as session:
        return await PostgresQuantRepository(session).list_working_paper_orders(account.id)


async def position(sessions, account):
    async with sessions() as session:
        detail = await service_on(session).get_account(account.user_id, account.id)
    return detail.positions[0]


async def book_all(sessions, account) -> None:
    for order in sorted(await working(sessions, account), key=lambda o: o.created_at):
        async with sessions() as session:
            repo = PostgresQuantRepository(session)
            account_now = await repo.get_paper_account(account.id)
            found = Match(price=D("100"), time=at(FRI, 10, 0, 5), source="tick")
            assert await PaperJobs().book(
                repo, account_now, order, found, at(FRI, 10, 0, 6), TickStats()
            )


async def test_lot_sell_of_todays_odd_buys_is_rejected(sessions) -> None:
    account = await new_account(sessions, day_trade=True)
    await give(sessions, account, "buy", 500, "100", at(THU, 10))
    await give(sessions, account, "buy", 500, "100", at(FRI, 9, 30))
    assert await place(sessions, account, lot_sell(1)) == "rejected"
    held = await position(sessions, account)
    assert (held.available_shares, held.odd_available_shares) == (500, 500)
    assert await place(sessions, account, odd_sell(500)) == "working"


async def test_odd_sell_of_old_shares_after_a_board_day_trade(sessions) -> None:
    account = await new_account(sessions, day_trade=True)
    await give(sessions, account, "buy", 500, "100", at(THU, 10))
    await give(sessions, account, "buy", 1000, "100", at(FRI, 9, 10))
    await give(sessions, account, "sell", 1000, "100", at(FRI, 9, 20))
    assert await place(sessions, account, odd_sell(500)) == "working"
    held = await position(sessions, account)
    assert (held.available_shares, held.odd_available_shares) == (0, 0)  # reserved


async def test_concurrent_lot_and_odd_sells_of_todays_odd_buys(sessions) -> None:
    # 500 old + 500 odd bought today: only the odd sell of the old 500 may ever be accepted
    for _ in range(5):
        account = await new_account(sessions, day_trade=True)
        await give(sessions, account, "buy", 500, "100", at(THU, 10))
        await give(sessions, account, "buy", 500, "100", at(FRI, 9, 30))
        statuses = await asyncio.gather(
            place(sessions, account, lot_sell(1)), place(sessions, account, odd_sell(500))
        )
        assert statuses == ["rejected", "working"]
        assert [(o.unit, o.shares) for o in await working(sessions, account)] == [("odd", 500)]


async def test_concurrent_lot_and_odd_sells_use_separate_pools(sessions) -> None:
    # 1,000 old + 1,000 board-lot bought today (day trade on): a 1-lot sell reserves today's
    # lot, so an odd sell of 999 old shares fits too, in either order
    for _ in range(5):
        account = await new_account(sessions, day_trade=True)
        await give(sessions, account, "buy", 1000, "100", at(THU, 10))
        await give(sessions, account, "buy", 1000, "100", at(FRI, 9, 30))
        statuses = await asyncio.gather(
            place(sessions, account, lot_sell(1)), place(sessions, account, odd_sell(999))
        )
        assert statuses == ["working", "working"]
        held = await position(sessions, account)
        assert (held.available_shares, held.odd_available_shares) == (1, 1)
    await book_all(sessions, account)
    async with sessions() as session:
        fills = await PostgresQuantRepository(session).list_paper_fills(account.id, epoch=0)
    sells = sorted((f.shares, f.unit, f.day_trade) for f in fills if f.side == "sell")
    assert sells == [(999, "odd", False), (1000, "lot", True)]


async def test_concurrent_sells_against_the_same_shares_accept_one(sessions) -> None:
    for _ in range(5):
        account = await new_account(sessions, day_trade=True)
        await give(sessions, account, "buy", 1000, "100", at(THU, 10))
        await give(sessions, account, "buy", 1000, "100", at(FRI, 9, 30))
        statuses = await asyncio.gather(
            place(sessions, account, lot_sell(2)), place(sessions, account, odd_sell(999))
        )
        assert sorted(statuses) == ["rejected", "working"], statuses
        rest = await working(sessions, account)
        assert len(rest) == 1 and rest[0].shares in (999, 2000)
