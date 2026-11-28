"""The one same-day sellability rule (``quant/paper_sellable``) and every caller that uses it:
order placement for both units, fill-time day-trade tax, ``Position.available_shares`` /
``odd_available_shares`` and AI proposal sizing. In-memory repository; the Postgres side is
``test_paper_sellable_pg.py``."""

from __future__ import annotations

import itertools
from decimal import Decimal
from uuid import uuid4

import pytest
from paper_proposal_support import answer, give_position, harness
from paper_support import FRI, THU, at, quote
from test_paper_odd_lots import SYM, give, lot, odd, setup

from quant_signal.application.paper_actions import load_book
from quant_signal.domain.paper import AccountPatch, PaperFillRecord
from quant_signal.quant.paper_book import replay
from quant_signal.quant.paper_matching import day_trade_shares
from quant_signal.quant.paper_proposal import AccountState, size_sell
from quant_signal.quant.paper_sellable import sellable

D = Decimal

# --- the pure rule --------------------------------------------------------------------

# held, board_bought, odd_bought, board_sold, odd_sold, day_trade, reserved_lot, reserved_odd
# -> old, old_remaining, day_trade_remaining, locked_today, odd_shares, lot_shares
CASES = {
    "nothing today": ((1500, 0, 0, 0, 0, True, 0, 0), (1500, 1500, 0, 0, 1500, 1500)),
    "nothing today, no day trade": (
        (1500, 0, 0, 0, 0, False, 0, 0),
        (1500, 1500, 0, 0, 1500, 1500),
    ),
    # defect 1: 500 old + 500 odd bought today; no lot can be sold (only 500 are sellable)
    "odd buy today, day trade on": ((1000, 0, 500, 0, 0, True, 0, 0), (500, 500, 0, 500, 500, 500)),
    "odd buy today, day trade off": (
        (1000, 0, 500, 0, 0, False, 0, 0),
        (500, 500, 0, 500, 500, 500),
    ),
    # defect 2: 500 old, a 1-lot day trade today; the 500 old stay odd-sellable
    "after a board day trade": ((500, 1000, 0, 1000, 0, True, 0, 0), (500, 500, 0, 0, 500, 500)),
    "board buy today, day trade off": (
        (2000, 1000, 0, 0, 0, False, 0, 0),
        (1000, 1000, 0, 1000, 1000, 1000),
    ),
    "board buy today, day trade on": (
        (2000, 1000, 0, 0, 0, True, 0, 0),
        (1000, 1000, 1000, 0, 1000, 2000),
    ),
    # a 1,500 board sell pairs 1,000 with today's buy, the other 500 come out of the old 1,000
    "board sells beyond today's buys": (
        (500, 1000, 0, 1500, 0, True, 0, 0),
        (1000, 500, 0, 0, 500, 500),
    ),
    "board sell without day trade": (
        (1000, 0, 0, 1000, 0, False, 0, 0),
        (2000, 1000, 0, 0, 1000, 1000),
    ),
    "odd sold earlier today": ((1000, 0, 0, 0, 50, False, 0, 0), (1050, 1000, 0, 0, 1000, 1000)),
    # a working lot sell reserves from today's day-tradable buys first ...
    "lot sell reserves today's lot first": (
        (2000, 1000, 0, 0, 0, True, 1000, 0),
        (1000, 1000, 1000, 0, 1000, 1000),
    ),
    # ... and only the rest from the old shares
    "lot sell spills into old shares": (
        (2000, 1000, 0, 0, 0, True, 2000, 0),
        (1000, 1000, 1000, 0, 0, 0),
    ),
    "lot sell without day trade uses old": (
        (1050, 0, 0, 0, 0, False, 1000, 0),
        (1050, 1050, 0, 0, 50, 50),
    ),
    "odd sell reserves old": ((1050, 0, 0, 0, 0, True, 0, 600), (1050, 1050, 0, 0, 450, 450)),
    "odd reserve against day-tradable lot": (
        (2000, 1000, 0, 0, 0, True, 0, 999),
        (1000, 1000, 1000, 0, 1, 1001),
    ),
    # 50 bonus shares booked at 08:30 count as held since the start of the day
    "bonus shares are old": ((1050, 1000, 0, 0, 0, False, 0, 0), (50, 50, 0, 1000, 50, 50)),
    "today's odd and lot, day trade on": (
        (1300, 1000, 300, 0, 0, True, 0, 0),
        (0, 0, 1000, 300, 0, 1000),
    ),
    "over-reserved never negative": ((100, 0, 0, 0, 0, False, 0, 500), (100, 100, 0, 0, 0, 0)),
}


@pytest.mark.parametrize("name", CASES)
def test_sellable_table(name) -> None:
    (held, bb, ob, bs, os_, dt, rl, ro), expected = CASES[name]
    got = sellable(
        held=held,
        board_bought=bb,
        odd_bought=ob,
        board_sold=bs,
        odd_sold=os_,
        allow_day_trade=dt,
        reserved_lot=rl,
        reserved_odd=ro,
    )
    assert (
        got.old,
        got.old_remaining,
        got.day_trade_remaining,
        got.locked_today,
        got.odd_shares,
        got.lot_shares,
    ) == expected
    assert got.lot_shares >= got.odd_shares
    assert got.for_unit("odd") == got.odd_shares and got.for_unit("lot") == got.lot_shares


def test_day_trade_quantity_pairs_with_unsold_board_buys_only() -> None:
    def qty(sell, **kw):
        return sellable(allow_day_trade=True, **kw).day_trade_qty(sell)

    assert qty(1000, held=2000, board_bought=1000) == 1000
    assert qty(2000, held=2000, board_bought=1000) == 1000
    assert qty(1000, held=1000, board_bought=1000, board_sold=500) == 500
    assert qty(1000, held=1500, odd_bought=500) == 0  # odd buys are never 當沖
    assert sellable(held=2000, board_bought=1000, allow_day_trade=False).day_trade_qty(1000) == 0


def test_board_lot_only_accounts_match_the_old_formulas() -> None:
    """Without odd-lot fills or orders the rule is exactly the pre-odd-lot behaviour."""
    for old, bought, sold, reserved, day_trade in itertools.product(
        (0, 1000, 3000), (0, 1000, 2000), (0, 1000, 2000, 4000), (0, 1000, 2000), (False, True)
    ):
        if sold > (old + bought if day_trade else old):
            continue  # impossible history
        held = old + bought - sold
        got = sellable(
            held=held,
            board_bought=bought,
            board_sold=sold,
            allow_day_trade=day_trade,
            reserved_lot=reserved,
        )
        locked = 0 if day_trade else bought
        assert got.lot_shares == max(0, held - reserved - locked), (old, bought, sold, reserved)
        for sell in (1000, 2000, 5000):
            expected = (
                day_trade_shares(sell, bought_today=bought, sold_today=sold) if day_trade else 0
            )
            assert got.day_trade_qty(sell) == expected


def test_the_book_classifies_by_the_stored_unit_not_the_share_count() -> None:
    def fill(shares, unit):
        return PaperFillRecord(
            order_id=uuid4(),
            account_id=uuid4(),
            symbol=SYM,
            side="buy",
            shares=shares,
            price=D("100"),
            amount=shares * 100,
            commission=1,
            tax=0,
            filled_at=at(FRI, 9, 30),
            price_source="tick",
            price_time=at(FRI, 9, 30),
            unit=unit,
        )

    book = replay([fill(500, "lot")])  # hypothetical sub-lot board fill: still a board buy
    assert book.board_bought_on(SYM, FRI) == 500
    book = replay([fill(500, "odd")])
    assert book.board_bought_on(SYM, FRI) == 0 and book.positions[SYM].odd_bought_on[FRI] == 500


async def test_fills_store_the_order_unit() -> None:
    repo, clock, service, jobs, user, acct = await setup()
    await service.place_order(user, acct, odd("buy", 50, "100"))
    await service.place_order(user, acct, lot("buy", "limit", 1, "100"))
    repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    assert sorted((f.shares, f.unit) for f in repo.paper.fills.values()) == [
        (50, "odd"),
        (1000, "lot"),
    ]


# --- defect 1: a board-lot sell may not sell today's odd buys ---------------------------


async def test_board_lot_sell_cannot_sell_todays_odd_buys_with_day_trade_on() -> None:
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 500, "100", at(THU, 10, 0))
    await give(repo, acct, "buy", 500, "100", at(FRI, 9, 30))
    sell = await service.place_order(user, acct, lot("sell", "limit", 1, "100"))
    assert sell.status == "rejected"
    assert "當日買進 500 股不可賣出（零股買進當日不可賣出）" in sell.reject_reason
    ok = await service.place_order(user, acct, odd("sell", 500, "100"))  # the old 500 can go
    assert ok.status == "working"


# --- defect 2: after a board-lot day trade the old shares stay odd-sellable --------------


async def test_odd_sell_of_old_shares_after_a_board_day_trade() -> None:
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 500, "100", at(THU, 10, 0))
    await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 10))
    await give(repo, acct, "sell", 1000, "100", at(FRI, 9, 20))
    sell = await service.place_order(user, acct, odd("sell", 500, "100"))
    assert sell.status == "working", sell.reject_reason
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.available_shares, position.odd_available_shares) == (0, 0)  # reserved
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    assert (await load_book(repo, acct, 0)).held(SYM) == 0
    fill = (await service.list_fills(user, acct)).fills[0]
    assert fill.shares == 500 and fill.day_trade is False


async def test_a_working_lot_sell_and_an_odd_sell_split_the_pools() -> None:
    # old 1,000 + 1,000 bought today (day trade on): a 1-lot sell takes today's lot, so an
    # odd sell of the old 1,000 still fits; whichever fills first, both fill
    for first in ("lot", "odd"):
        repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
        await give(repo, acct, "buy", 1000, "100", at(THU, 10, 0))
        await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))
        requests = {"lot": lot("sell", "limit", 1, "100"), "odd": odd("sell", 999, "100")}
        for unit in (first, "odd" if first == "lot" else "lot"):
            placed = await service.place_order(user, acct, requests[unit])
            assert placed.status == "working", (first, unit, placed.reject_reason)
        third = await service.place_order(user, acct, odd("sell", 2, "100"))
        assert third.status == "rejected", first  # 1 old share left
        repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
        await jobs.tick(repo, at(FRI, 10, 0, 6))
        fills = sorted(
            (f.shares, f.day_trade)
            for f in (await service.list_fills(user, acct)).fills
            if f.side == "sell"
        )
        assert fills == [(999, False), (1000, True)], first  # the lot is the day trade


# --- defect 3: positions say what an odd-lot sell can use ------------------------------


async def test_position_odd_available_shares_follows_the_server_rule() -> None:
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 300, "100", at(FRI, 9, 30))
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.available_shares, position.odd_available_shares) == (0, 0)
    sell = await service.place_order(user, acct, odd("sell", 300, "100"))
    assert sell.status == "rejected"

    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 1000, "100", at(THU, 10, 0))
    await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))
    await give(repo, acct, "buy", 40, "100", at(FRI, 9, 31))
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.available_shares, position.odd_available_shares) == (2000, 1000)
    await service.place_order(user, acct, odd("sell", 600, "100"))
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.available_shares, position.odd_available_shares) == (1400, 400)


async def test_board_only_positions_keep_their_available_shares() -> None:
    for day_trade in (False, True):
        repo, clock, service, jobs, user, acct = await setup(allow_day_trade=day_trade)
        await give(repo, acct, "buy", 2000, "100", at(THU, 10, 0))
        await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))
        await service.place_order(user, acct, lot("sell", "limit", 1, "100"))
        position = (await service.get_account(user, acct)).positions[0]
        # held 3,000 - 1,000 reserved - (today's 1,000 unless day trading)
        assert position.available_shares == (2000 if day_trade else 1000)


# --- defect 4: proposal sells prefer board lots -----------------------------------------


def state(held, sellable_shares, odd_sellable) -> AccountState:
    return AccountState(
        equity=1_000_000,
        available_cash=900_000,
        commission_discount=D(1),
        held_shares=held,
        sellable_shares=sellable_shares,
        odd_sellable_shares=odd_sellable,
        symbol=SYM,
    )


@pytest.mark.parametrize(
    ("hint", "st", "expected"),
    [
        # one lot bought today on a day-trade account: a 1-lot day-trade sell is legal
        ("small", state(1000, 1000, 0), ("lot", 1, 1000)),
        ("normal", state(1000, 1000, 0), ("lot", 1, 1000)),
        ("normal", state(1000, 1000, 1000), ("lot", 1, 1000)),
        ("full", state(3000, 3000, 3000), ("lot", 3, 3000)),
        ("normal", state(3000, 3000, 3000), ("lot", 1, 1000)),
        ("normal", state(1050, 1050, 1050), ("lot", 1, 1000)),
        # under one lot sellable: odd lots from the odd-sellable shares
        ("normal", state(500, 500, 500), ("odd", 0, 250)),
        ("full", state(500, 500, 500), ("odd", 0, 500)),
        ("normal", state(1500, 500, 500), ("odd", 0, 500)),
        ("full", state(1050, 50, 50), ("odd", 0, 50)),
        ("full", state(800, 800, 300), ("odd", 0, 300)),
    ],
)
def test_size_sell_prefers_board_lots(hint, st, expected) -> None:
    checks: list = []
    size = size_sell(hint, st, checks)
    assert (size.unit, size.lots, size.shares) == expected
    assert not [c for c in checks if c.level == "blocked"]


def test_size_sell_blocks_when_only_todays_buys_are_left() -> None:
    checks: list = []
    assert not size_sell("normal", state(300, 300, 0), checks)
    assert [(c.code, c.message) for c in checks] == [
        ("blocked_not_sellable", "持有 300 股，但今日買進的股數不可用零股賣出")
    ]


async def test_day_trade_sell_proposal_of_a_lot_bought_today() -> None:
    for hint in ("small", "normal"):
        h = await harness(
            answer(action="sell", entry_price=100, size_hint=hint, stop_loss=None, take_profit=None)
        )
        await h.paper.update_account(h.user, h.account_id, AccountPatch(allow_day_trade=True))
        await give_position(h.repo, h.account_id, lots=1, when=at(FRI, 9, 30))
        proposal = await h.create()
        assert proposal.order is not None, [c.message for c in proposal.checks]
        assert (proposal.order.unit, proposal.order.lots) == ("lot", 1), hint
