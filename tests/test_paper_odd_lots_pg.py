"""Odd-lot (盤中零股) orders on real Postgres: concurrent sells, row CHECKs, reserves, the
migration backfill. Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a database
migrated to head (the migration test creates and drops a database of its own)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from paper_support import FRI, THU, at
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.paper_jobs import PaperJobs, TickStats, ledger_entries
from quant_signal.application.paper_trading import PaperService
from quant_signal.domain.models import MarketStockDay
from quant_signal.domain.paper import (
    AccountPatch,
    OrderRequest,
    PaperAccountRecord,
    PaperFillRecord,
    PaperOrderRecord,
)
from quant_signal.infrastructure.db.models import UserRow
from quant_signal.infrastructure.db.repository import PostgresQuantRepository
from quant_signal.quant.paper_matching import Match, compute_fill

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

D = Decimal
SYMBOL = "9996.TW"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await PostgresQuantRepository(session).upsert_market_stock_days(
            [
                MarketStockDay(
                    symbol=SYMBOL,
                    name="零股測試",
                    market="TW",
                    trading_date=THU,
                    open=100.0,
                    high=100.0,
                    low=100.0,
                    close=100.0,
                    volume=1,
                    turnover_value=1.0,
                    change=0.0,
                    available_at=datetime(2026, 11, 26, 8, 0, tzinfo=UTC),
                    source="twse_official",
                )
            ]
        )
    yield factory
    async with factory() as session:
        await session.execute(text("DELETE FROM users WHERE google_sub LIKE 'zz-odd-%'"))
        await session.execute(
            text("DELETE FROM market_stock_daily WHERE symbol = :s"), {"s": SYMBOL}
        )
        await session.commit()
    await engine.dispose()


async def new_account(sessions, *, cash=1_000_000, day_trade=False) -> PaperAccountRecord:
    user_id = uuid4()
    async with sessions() as session:
        session.add(UserRow(id=user_id, google_sub=f"zz-odd-{uuid4().hex}", email="zz@x.com"))
        await session.commit()
        account = PaperAccountRecord(
            user_id=user_id,
            name="t",
            initial_cash=cash,
            allow_day_trade=day_trade,
            created_at=at(THU, 8),
        )
        repo = PostgresQuantRepository(session)
        assert await repo.create_paper_account(account, max_accounts=3) == "created"
    return account


async def give(sessions, account, side, shares, price, when) -> PaperOrderRecord:
    """A filled order straight into the books through the real repository methods."""
    unit = "odd" if shares < 1000 else "lot"
    parts = compute_fill(
        side, shares, D(price), symbol=SYMBOL, min_commission=1 if unit == "odd" else None
    )
    order = PaperOrderRecord(
        account_id=account.id,
        symbol=SYMBOL,
        name="零股測試",
        side=side,
        order_type="limit" if unit == "odd" else "market",
        limit_price=D(price) if unit == "odd" else None,
        lots=0 if unit == "odd" else shares // 1000,
        shares=shares,
        unit=unit,
        session_date=when.date(),
        created_at=when,
        updated_at=when,
    )
    fill = PaperFillRecord(
        order_id=order.id,
        account_id=account.id,
        symbol=SYMBOL,
        side=side,
        shares=shares,
        price=D(price),
        amount=parts.amount,
        commission=parts.commission,
        tax=parts.tax,
        filled_at=when,
        price_source="tick",
        price_time=when,
        unit=unit,
    )
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await repo.add_paper_order(order)
        assert await repo.apply_paper_fill(fill, ledger_entries(fill, when), now=when)
    return order


async def hold_lot_and_odd(sessions, account) -> None:
    """One board lot plus 50 odd shares, bought Thursday."""
    await give(sessions, account, "buy", 1000, "100", at(THU, 10))
    await give(sessions, account, "buy", 50, "100", at(THU, 10, 1))


def service_on(session, *, now=None) -> PaperService:
    return PaperService(PostgresQuantRepository(session), clock=lambda: now or at(FRI, 10, 0))


def odd_sell(shares) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL,
        side="sell",
        order_type="limit",
        limit_price=D("100"),
        unit="odd",
        shares=shares,
    )


def lot_sell(lots=1) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL, side="sell", order_type="limit", limit_price=D("100"), lots=lots
    )


async def place(sessions, account, request) -> str:
    async with sessions() as session:
        order = await service_on(session).place_order(account.user_id, account.id, request)
    return order.status


# --- selling ----------------------------------------------------------------------


async def test_two_concurrent_odd_sells_cannot_oversell(sessions) -> None:
    for _ in range(5):
        account = await new_account(sessions)
        await hold_lot_and_odd(sessions, account)
        statuses = await asyncio.gather(
            place(sessions, account, odd_sell(600)), place(sessions, account, odd_sell(600))
        )
        assert sorted(statuses) == ["rejected", "working"], statuses
        async with sessions() as session:
            working = await PostgresQuantRepository(session).list_working_paper_orders(account.id)
        assert [(o.unit, o.shares) for o in working] == [("odd", 600)]


async def test_concurrent_lot_and_odd_sells_never_exceed_the_holding(sessions) -> None:
    for _ in range(4):
        account = await new_account(sessions)
        await hold_lot_and_odd(sessions, account)
        statuses = await asyncio.gather(
            place(sessions, account, lot_sell(1)),
            place(sessions, account, odd_sell(50)),
            place(sessions, account, odd_sell(50)),
            place(sessions, account, lot_sell(1)),
        )
        async with sessions() as session:
            working = await PostgresQuantRepository(session).list_working_paper_orders(account.id)
        assert statuses.count("working") == len(working)
        assert sum(o.shares for o in working) <= 1050
        # whichever got the account lock first: one lot + one odd, or both odd (then no lot fits)
        assert sorted(o.shares for o in working) in ([50, 1000], [50, 50]), statuses


async def test_a_sell_after_a_fill_sees_the_new_holding(sessions) -> None:
    account = await new_account(sessions)
    await hold_lot_and_odd(sessions, account)
    await give(sessions, account, "sell", 50, "100", at(FRI, 9, 30))  # sold earlier today
    # the 50 shares sold earlier were the odd ones; the lot is what is left, and it can be
    # sold in shares: 50 odd out of it, then no whole lot is left to sell
    assert await place(sessions, account, odd_sell(50)) == "working"
    assert await place(sessions, account, lot_sell(1)) == "rejected"
    async with sessions() as session:
        detail = await service_on(session).get_account(account.user_id, account.id)
    position = detail.positions[0]
    assert (position.shares, position.lots, position.odd_shares) == (1000, 1, 0)
    assert position.available_shares == 950


# --- storage ----------------------------------------------------------------------


async def test_the_unit_checks_hold_in_the_database(sessions) -> None:
    account = await new_account(sessions)
    now = at(FRI, 10)
    base = {
        "account_id": account.id,
        "symbol": SYMBOL,
        "name": "x",
        "side": "buy",
        "session_date": FRI,
        "created_at": now,
        "updated_at": now,
    }
    good = [
        PaperOrderRecord(
            **base, order_type="limit", unit="odd", lots=0, shares=1, limit_price=D(9)
        ),
        PaperOrderRecord(
            **base, order_type="limit", unit="odd", lots=0, shares=999, limit_price=D(9)
        ),
        PaperOrderRecord(**base, order_type="market", unit="lot", lots=7, shares=7000),
    ]
    for order in good:
        async with sessions() as session:
            await PostgresQuantRepository(session).add_paper_order(order)
        async with sessions() as session:
            stored = await PostgresQuantRepository(session).get_paper_order(order.id)
        assert (stored.unit, stored.lots, stored.shares) == (order.unit, order.lots, order.shares)
    bad = [
        {"order_type": "limit", "unit": "odd", "lots": 1, "shares": 5},
        {"order_type": "limit", "unit": "odd", "lots": 0, "shares": 1000},
        {"order_type": "limit", "unit": "odd", "lots": 0, "shares": 0},
        {"order_type": "market", "unit": "odd", "lots": 0, "shares": 5},
        {"order_type": "market", "unit": "lot", "lots": 2, "shares": 1000},
        {"order_type": "market", "unit": "lot", "lots": 0, "shares": 0},
    ]
    for extra in bad:
        async with sessions() as session:
            with pytest.raises(IntegrityError):
                await PostgresQuantRepository(session).add_paper_order(
                    PaperOrderRecord(**base, limit_price=D(9), **extra)
                )
    async with sessions() as session:
        with pytest.raises(IntegrityError):  # an unknown unit
            await session.execute(
                text(
                    "INSERT INTO paper_orders (id, account_id, symbol, name, side, order_type,"
                    " lots, shares, unit, status, session_date, created_at, updated_at)"
                    " VALUES (:id, :a, 'x', 'x', 'buy', 'market', 1, 1000, 'half', 'working',"
                    " :d, now(), now())"
                ),
                {"id": uuid4(), "a": account.id, "d": FRI},
            )


async def test_odd_fills_book_through_postgres_and_count_as_open_positions(sessions) -> None:
    account = await new_account(sessions)
    now = at(FRI, 10)
    async with sessions() as session:
        order = await service_on(session, now=now).place_order(
            account.user_id,
            account.id,
            OrderRequest(
                symbol=SYMBOL, side="buy", order_type="limit", limit_price=D("100"),
                unit="odd", shares=7,
            ),
        )  # fmt: skip
        assert order.reserved_cash == 701
        stored = await PostgresQuantRepository(session).get_paper_order(order.id)
        found = Match(price=D("100"), time=at(FRI, 10, 0, 5), source="tick")
        account_now = await PostgresQuantRepository(session).get_paper_account(account.id)
        booked = await PaperJobs().book(
            PostgresQuantRepository(session), account_now, stored, found, now, TickStats()
        )
        assert booked
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        fills = await repo.list_paper_fills(account.id, epoch=0)
        assert [(f.shares, f.amount, f.commission) for f in fills] == [(7, 700, 1)]
        assert await repo.paper_cash(account.id, 0) == 1_000_000 - 701
        assert SYMBOL in await repo.list_open_position_symbols()  # 7 shares are a position
        detail = await service_on(session, now=at(FRI, 11)).get_account(account.user_id, account.id)
        assert detail.positions[0].shares == 7 and detail.positions[0].odd_shares == 7


async def test_a_discount_change_resizes_odd_reserves_in_postgres(sessions) -> None:
    account = await new_account(sessions)
    async with sessions() as session:
        service = service_on(session)
        odd_buy = await service.place_order(
            account.user_id,
            account.id,
            OrderRequest(
                symbol=SYMBOL, side="buy", order_type="limit", limit_price=D("100"),
                unit="odd", shares=1,
            ),
        )  # fmt: skip
        board = await service.place_order(
            account.user_id,
            account.id,
            OrderRequest(
                symbol=SYMBOL, side="buy", order_type="limit", limit_price=D("100"), lots=1
            ),
        )
        assert (odd_buy.reserved_cash, board.reserved_cash) == (101, 100_142)
        await service.update_account(
            account.user_id, account.id, AccountPatch(commission_discount=D("0.6"))
        )
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        reserves = {o.id: o.reserved_cash for o in await repo.list_working_paper_orders(account.id)}
    assert reserves == {odd_buy.id: 101, board.id: 100_085}


# --- the migration ----------------------------------------------------------------


def alembic(url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": url}  # always explicit: never the default database
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


async def test_the_migration_backfills_and_downgrades_only_without_odd_orders() -> None:
    base = make_url(DATABASE_URL)  # type: ignore[arg-type]
    name = f"odd_mig_{uuid4().hex[:10]}"
    admin = create_async_engine(base, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    engine = create_async_engine(url)
    try:
        await asyncio.to_thread(alembic, url, "upgrade", "0027_paper_transfers")
        user, account = uuid4(), uuid4()
        orders = [(uuid4(), 1), (uuid4(), 3), (uuid4(), 120)]
        proposal = uuid4()
        fill_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, google_sub, email) VALUES (:u, :s, 'a@x.com')"),
                {"u": user, "s": f"mig-{uuid4().hex}"},
            )
            await conn.execute(
                text("INSERT INTO paper_accounts (id, user_id, name, initial_cash)"
                     " VALUES (:a, :u, 'n', 1000000)"),
                {"a": account, "u": user},
            )  # fmt: skip
            for order_id, lots in orders:
                await conn.execute(
                    text(
                        "INSERT INTO paper_orders (id, account_id, symbol, name, side, order_type,"
                        " lots, status, session_date, created_at, updated_at)"
                        " VALUES (:i, :a, '2330.TW', 'x', 'buy', 'market', :l, 'filled',"
                        " '2026-11-27', now(), now())"
                    ),
                    {"i": order_id, "a": account, "l": lots},
                )
            await conn.execute(
                text(
                    "INSERT INTO paper_fills (id, order_id, account_id, symbol, side, shares,"
                    " price, amount, commission, tax, filled_at, price_source, price_time)"
                    " VALUES (:f, :o, :a, '2330.TW', 'buy', 1000, 100, 100000, 142, 0, now(),"
                    " 'tick', now())"
                ),
                {"f": fill_id, "o": orders[0][0], "a": account},
            )
            await conn.execute(
                text(
                    "INSERT INTO paper_proposals (id, user_id, account_id, symbol, name, as_of,"
                    " created_at, expires_at, status, action, side, limit_price, lots, payload)"
                    " VALUES (:p, :u, :a, '2330.TW', 'x', '2026-11-26', now(), now(), 'pending',"
                    " 'buy', 'buy', 100, 2, '{}'::jsonb)"
                ),
                {"p": proposal, "u": user, "a": account},
            )
            await conn.execute(
                text(
                    "INSERT INTO paper_proposals (id, user_id, account_id, symbol, name, as_of,"
                    " created_at, expires_at, status, action, payload)"
                    " VALUES (:p, :u, :a, '2317.TW', 'x', '2026-11-26', now(), now(), 'expired',"
                    " 'hold', '{}'::jsonb)"
                ),
                {"p": uuid4(), "u": user, "a": account},
            )

        await asyncio.to_thread(alembic, url, "upgrade", "head")
        async with engine.begin() as conn:
            rows = (
                await conn.execute(
                    text("SELECT lots, unit, shares FROM paper_orders ORDER BY lots")
                )
            ).all()
            assert [tuple(r) for r in rows] == [
                (1, "lot", 1000),
                (3, "lot", 3000),
                (120, "lot", 120_000),
            ]
            prop = (
                await conn.execute(
                    text("SELECT lots, unit, shares FROM paper_proposals WHERE id = :p"),
                    {"p": proposal},
                )
            ).one()
            assert tuple(prop) == (2, "lot", 2000)
            fill_unit = (await conn.execute(text("SELECT unit FROM paper_fills"))).scalar_one()
            assert fill_unit == "lot"  # existing fills are board-lot fills
            hold = (
                await conn.execute(
                    text("SELECT unit, shares FROM paper_proposals WHERE action = 'hold'")
                )
            ).one()
            assert tuple(hold) == (None, None)  # nothing to backfill without an order
            odd_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO paper_orders (id, account_id, symbol, name, side, order_type,"
                    " limit_price, lots, shares, unit, status, session_date, created_at,"
                    " updated_at)"
                    " VALUES (:i, :a, '2330.TW', 'x', 'buy', 'limit', 10, 0, 50, 'odd', 'working',"
                    " '2026-11-27', now(), now())"
                ),
                {"i": odd_id, "a": account},
            )
        # an old-style insert (no unit / shares) can no longer be made: shares is required
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO paper_orders (id, account_id, symbol, name, side, order_type,"
                        " lots, status, session_date, created_at, updated_at)"
                        " VALUES (:i, :a, '2330.TW', 'x', 'buy', 'market', 1, 'working',"
                        " '2026-11-27', now(), now())"
                    ),
                    {"i": uuid4(), "a": account},
                )

        # with an odd-lot order on the books the downgrade refuses and changes nothing
        with pytest.raises(subprocess.CalledProcessError) as refused:
            await asyncio.to_thread(alembic, url, "downgrade", "0027_paper_transfers")
        assert "存在零股委託，無法降版" in refused.value.stderr
        assert "Odd-lot paper orders exist" in refused.value.stderr
        async with engine.begin() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM paper_orders"))).scalar_one() == 4
            assert (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one() != "0027_paper_transfers"
            await conn.execute(text("DELETE FROM paper_orders WHERE unit = 'odd'"))
        # with none it drops the columns and constraints cleanly
        await asyncio.to_thread(alembic, url, "downgrade", "0027_paper_transfers")
        async with engine.begin() as conn:
            kept = (await conn.execute(text("SELECT count(*) FROM paper_orders"))).scalar_one()
            assert kept == 3
            assert (await conn.execute(text("SELECT count(*) FROM paper_fills"))).scalar_one() == 1
            cols = (
                await conn.execute(
                    text(
                        "SELECT table_name, column_name FROM information_schema.columns"
                        " WHERE (table_name IN ('paper_orders', 'paper_proposals')"
                        " AND column_name IN ('unit', 'shares'))"
                        " OR (table_name = 'paper_fills' AND column_name = 'unit')"
                    )
                )
            ).all()
            assert cols == []
            checks = (
                await conn.execute(
                    text(
                        "SELECT conname FROM pg_constraint WHERE conname IN"
                        " ('ck_paper_orders_unit', 'ck_paper_orders_unit_shares',"
                        " 'ck_paper_fills_unit', 'ck_paper_orders_lots')"
                    )
                )
            ).all()
            assert [r[0] for r in checks] == ["ck_paper_orders_lots"]
        await asyncio.to_thread(alembic, url, "upgrade", "head")
        async with engine.begin() as conn:
            rows = (await conn.execute(text("SELECT shares FROM paper_orders ORDER BY lots"))).all()
            assert [r[0] for r in rows] == [1000, 3000, 120_000]
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()
