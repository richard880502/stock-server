"""Odd-lot (盤中零股) paper orders on the in-memory repository: validation, costs, reserves,
matching, selling in shares, day-trade rules, snapshots, stock dividends and the rules text."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from paper_support import FRI, MON, THU, Clock, at, bar, market_repo, new_user, quote
from pydantic import ValidationError
from test_paper_dividends import event

from quant_signal.application.paper_actions import load_book
from quant_signal.application.paper_jobs import PaperJobs, ledger_entries
from quant_signal.application.paper_trading import PaperInvalid, PaperService, paper_rules
from quant_signal.domain.paper import (
    AccountCreate,
    AccountPatch,
    OrderRequest,
    PaperFillRecord,
    PaperOrderRecord,
)
from quant_signal.domain.tw_trading import DEFAULT_COSTS, commission, transaction_tax
from quant_signal.quant.paper_matching import compute_fill

D = Decimal
SYM = "1101.TW"


def lot(side="buy", kind="market", lots=1, limit=None, symbol=SYM) -> OrderRequest:
    return OrderRequest(
        symbol=symbol,
        side=side,
        order_type=kind,
        limit_price=None if limit is None else D(limit),
        lots=lots,
    )


def odd(side="buy", shares=10, limit="100", symbol=SYM) -> OrderRequest:
    return OrderRequest(
        symbol=symbol,
        side=side,
        order_type="limit",
        limit_price=D(limit),
        unit="odd",
        shares=shares,
    )


async def setup(now=None, *, cash=1_000_000, odd_min=1, **account):
    repo = await market_repo()
    repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 9, 59))
    clock = Clock(now or at(FRI, 10, 0))
    service = PaperService(repo, clock=clock, odd_min_commission=odd_min)
    user = new_user()
    summary = await service.create_account(
        user, AccountCreate(name="主帳戶", initial_cash=cash, **account)
    )
    return repo, clock, service, PaperJobs(odd_min_commission=odd_min), user, summary.id


async def give(repo, account_id, side, shares, price, when, *, symbol=SYM, unit=None):
    """Book a fill straight into the ledger (no matcher, no cash check)."""
    unit = unit or ("odd" if shares < 1000 else "lot")
    parts = compute_fill(
        side,
        shares,
        D(price),
        symbol=symbol,
        min_commission=1 if unit == "odd" else None,
    )
    order = PaperOrderRecord(
        account_id=account_id,
        symbol=symbol,
        name="台泥",
        side=side,
        order_type="limit" if unit == "odd" else "market",
        limit_price=D(price) if unit == "odd" else None,
        lots=0 if unit == "odd" else shares // 1000,
        shares=shares,
        unit=unit,
        status="filled",
        session_date=when.date(),
        created_at=when,
        updated_at=when,
    )
    fill = PaperFillRecord(
        order_id=order.id,
        account_id=account_id,
        symbol=symbol,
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
    repo.paper.orders[order.id] = order
    repo.paper.fills[fill.id] = fill
    repo.paper.fill_by_order[order.id] = fill.id
    repo.paper.ledger.extend(ledger_entries(fill, when))
    return fill


# --- validation --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"lots": 0}, "張數必須介於 1 到 10,000 張之間"),
        ({"lots": 10_001}, "張數必須介於 1 到 10,000 張之間"),
        ({}, "請提供張數"),
        ({"lots": 1, "shares": 50}, "整張委託不可帶股數"),
        ({"unit": "odd", "order_type": "limit", "limit_price": "10"}, "必須提供股數"),
        (
            {"unit": "odd", "order_type": "limit", "limit_price": "10", "shares": 0},
            "零股股數必須介於 1 到 999 股之間",
        ),
        (
            {"unit": "odd", "order_type": "limit", "limit_price": "10", "shares": 1000},
            "零股股數必須介於 1 到 999 股之間",
        ),
        (
            {"unit": "odd", "order_type": "limit", "limit_price": "10", "shares": 5, "lots": 1},
            "零股委託不可帶張數",
        ),
        ({"unit": "odd", "order_type": "market", "shares": 5}, "零股只能下限價單"),
        ({"unit": "weird", "lots": 1}, "unit"),
    ],
)
def test_request_validation_matrix(body, message) -> None:
    base = {"symbol": SYM, "side": "buy", "order_type": "market"}
    with pytest.raises(ValidationError) as excinfo:
        OrderRequest(**{**base, **body})
    assert message in str(excinfo.value)


def test_valid_requests_of_both_units() -> None:
    assert lot(lots=3).total_shares == 3000 and lot(lots=3).unit == "lot"
    assert odd(shares=1).total_shares == 1 and odd(shares=999).total_shares == 999
    zero = OrderRequest(
        symbol=SYM,
        side="sell",
        order_type="limit",
        limit_price=D("9"),
        unit="odd",
        shares=5,
        lots=0,
    )
    assert zero.lots == 0 and zero.total_shares == 5


async def test_the_service_refuses_malformed_odd_orders_even_without_the_rest_model() -> None:
    repo, _, service, _, user, acct = await setup()

    def raw(**kw):
        base = dict(
            symbol=SYM, side="buy", order_type="limit", limit_price=D("100"), unit="odd",
            lots=0, shares=5, note=None, proposal_id=None,
        )  # fmt: skip
        return OrderRequest.model_construct(**{**base, **kw})

    for bad, reason in [
        (raw(order_type="market", limit_price=None), "零股只能下限價單"),
        (raw(shares=0), "零股股數"),
        (raw(shares=1000), "零股股數"),
        (raw(lots=1), "零股股數"),
    ]:
        with pytest.raises(PaperInvalid, match=reason):
            await service.place_order(user, acct, bad)
        with pytest.raises(PaperInvalid, match=reason):
            await service.preview(user, acct, bad)
    assert (await service.list_orders(user, acct)).orders == []


# --- placement, preview, reserves ---------------------------------------------------


async def test_preview_and_placement_carry_unit_shares_and_the_fee_minimum() -> None:
    repo, _, service, _, user, acct = await setup()
    preview = await service.preview(user, acct, odd(shares=10))
    assert preview.ok and (preview.unit, preview.lots, preview.shares) == ("odd", 0, 10)
    assert preview.min_commission == 1 and preview.estimated_commission == 1
    assert preview.estimated_amount == 1000 and preview.reserve == 1001  # 1,000 + the NT$1 fee
    assert preview.available_cash_after == 1_000_000 - 1001
    board = await service.preview(user, acct, lot(kind="limit", limit="100"))
    assert (board.unit, board.lots, board.shares, board.min_commission) == ("lot", 1, 1000, 20)
    assert board.reserve == 100_142

    order = await service.place_order(user, acct, odd(shares=10))
    assert order.status == "working" and order.reserved_cash == 1001
    assert (order.unit, order.lots, order.shares) == ("odd", 0, 10)
    listed = (await service.list_orders(user, acct)).orders[0]
    assert (listed.unit, listed.lots, listed.shares) == ("odd", 0, 10)
    board_order = await service.place_order(user, acct, lot(kind="limit", limit="100", lots=2))
    assert (board_order.unit, board_order.lots, board_order.shares) == ("lot", 2, 2000)


async def test_reserves_are_in_shares_and_funds_are_checked_in_shares() -> None:
    repo, _, service, _, user, acct = await setup(cash=100_000)
    first = await service.place_order(user, acct, odd(shares=500))  # 50,000 + floor(71.25)
    assert first.reserved_cash == 50_071
    second = await service.place_order(user, acct, odd(shares=498))  # 49,800 + floor(70.97)
    assert second.status == "working" and second.reserved_cash == 49_870
    summary = (await service.list_accounts(user))[0]
    assert summary.available_cash == 100_000 - 50_071 - 49_870 == 59
    third = await service.place_order(user, acct, odd(shares=1))  # 100 + NT$1
    assert third.status == "rejected" and "可用資金不足" in third.reject_reason
    assert "NT$101" in third.reject_reason and "NT$59" in third.reject_reason
    await service.cancel_order(user, acct, first.id)  # 50,130 free
    too_big = await service.place_order(user, acct, odd(shares=999))  # 99,900 + 142 = 100,042
    assert too_big.status == "rejected"
    await service.cancel_order(user, acct, second.id)
    fits = await service.place_order(user, acct, odd(shares=998))  # 99,800 + 142 = 99,942
    assert fits.status == "working" and fits.reserved_cash == 99_942
    assert (await service.list_accounts(user))[0].available_cash == 58


async def test_odd_orders_obey_ticks_price_limits_and_etf_rules() -> None:
    repo, _, service, _, user, acct = await setup()
    repo.quotes_latest["0050.TW"] = quote("0050.TW", 150, at(FRI, 9, 59), reference=150)
    cases = [
        (odd(limit="100.3"), "升降單位"),
        (odd(limit="120"), "漲跌幅"),
        (odd(limit="80"), "漲跌幅"),
        (odd(symbol="0050.TW", limit="150.03"), "升降單位"),
    ]
    for request, reason in cases:
        order = await service.place_order(user, acct, request)
        assert order.status == "rejected" and reason in order.reject_reason, request
        assert order.unit == "odd"
    etf = await service.place_order(user, acct, odd(symbol="0050.TW", shares=7, limit="150.05"))
    assert etf.status == "working" and etf.reserved_cash == 1051  # 7 x 150.05 = 1,050.35 -> 1,050
    unknown = await service.place_order(user, acct, odd(symbol="9999.TW"))
    assert unknown.status == "rejected" and "找不到股票" in unknown.reject_reason


# --- costs -------------------------------------------------------------------------


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("shares", [1000, 2000, 7000, 12_000])
@pytest.mark.parametrize("price", ["12.34", "100", "550.5", "1999.5"])
@pytest.mark.parametrize("discount", ["1.0", "0.6", "0.28"])
def test_board_lot_costs_are_unchanged_by_the_odd_lot_minimum(side, shares, price, discount):
    """Board-lot fills never see the odd-lot minimum: same result as the plain tw_trading math."""
    from quant_signal.domain.tw_trading import TWCostConfig

    got = compute_fill(side, shares, D(price), symbol=SYM, commission_discount=D(discount))
    explicit = compute_fill(
        side, shares, D(price), symbol=SYM, commission_discount=D(discount), min_commission=20
    )
    assert got == explicit
    config = TWCostConfig(commission_discount=D(discount))
    amount = got.amount
    assert got.commission == commission(amount, config) >= 20
    assert got.tax == (0 if side == "buy" else transaction_tax(amount, symbol=SYM, config=config))
    assert DEFAULT_COSTS.min_commission == 20


def test_odd_lot_fills_use_their_own_minimum() -> None:
    tiny = compute_fill("buy", 1, D("100"), symbol=SYM, min_commission=1)
    assert (tiny.amount, tiny.commission, tiny.tax) == (100, 1, 0)  # floor(0.1425) = 0 -> NT$1
    assert compute_fill("buy", 1, D("100"), symbol=SYM).commission == 20  # board minimum
    discounted = compute_fill(
        "buy", 3, D("50"), symbol=SYM, commission_discount=D("0.28"), min_commission=1
    )
    assert discounted.commission == 1
    big = compute_fill("buy", 999, D("500"), symbol=SYM, min_commission=1)
    assert big.commission == 711  # floor(499,500 x 0.001425): above the minimum, not raised
    five = compute_fill("buy", 1, D("100"), symbol=SYM, min_commission=5)
    assert five.commission == 5


def test_odd_lot_taxes_are_unchanged() -> None:
    stock = compute_fill("sell", 100, D("105"), symbol=SYM, min_commission=1)
    assert (stock.amount, stock.commission, stock.tax) == (10_500, 14, 31)  # 0.3%
    etf = compute_fill("sell", 10, D("160"), symbol="0050.TW", min_commission=1)
    assert (etf.amount, etf.commission, etf.tax) == (1600, 2, 1)  # ETF 0.1%
    bond = compute_fill("sell", 500, D("15"), symbol="00679B.TW", trade_date=THU, min_commission=1)
    assert bond.tax == 0  # 債券 ETF exempt through 2026-12-31


async def test_fills_book_the_odd_minimum_and_the_configured_value() -> None:
    for odd_min, fee in ((1, 1), (5, 5)):
        repo, clock, service, jobs, user, acct = await setup(odd_min=odd_min)
        order = await service.place_order(user, acct, odd(shares=1))
        assert order.reserved_cash == 100 + fee
        repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 0, 5))
        await jobs.tick(repo, at(FRI, 10, 0, 6))
        detail = await service.get_account(user, acct)
        fill = (await service.list_fills(user, acct)).fills[0]
        assert (fill.shares, fill.amount, fill.commission) == (1, 100, fee)
        assert detail.cash == 1_000_000 - 100 - fee and detail.available_cash == detail.cash
        assert detail.positions[0].shares == 1 and detail.positions[0].lots == 0
        assert detail.positions[0].odd_shares == 1


async def test_discount_change_resizes_odd_reserves_with_the_odd_minimum() -> None:
    repo, _, service, _, user, acct = await setup()
    odd_order = await service.place_order(user, acct, odd(shares=1))  # 100 + max(0, 1) = 101
    board_order = await service.place_order(user, acct, lot(kind="limit", limit="100"))
    assert (odd_order.reserved_cash, board_order.reserved_cash) == (101, 100_142)
    await service.update_account(user, acct, AccountPatch(commission_discount=D("0.6")))
    working = {o.id: o for o in (await service.list_orders(user, acct)).orders}
    assert working[odd_order.id].reserved_cash == 101  # floor(0.0855) = 0 -> NT$1 still
    assert working[board_order.id].reserved_cash == 100_085  # 100,000 + floor(85.5)


# --- matching and expiry -----------------------------------------------------------


async def test_an_odd_limit_order_matches_like_a_board_lot_limit() -> None:
    repo, _, service, jobs, user, acct = await setup()
    odd_buy = await service.place_order(user, acct, odd(shares=10, limit="100"))
    board_buy = await service.place_order(user, acct, lot(kind="limit", limit="100"))
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))  # above the limit: no fill
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    assert len((await service.list_orders(user, acct, status="working")).orders) == 2
    repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 1, 5))  # touches the limit
    stats = await jobs.tick(repo, at(FRI, 10, 1, 6))
    assert stats.matched == 2
    orders = {o.id: o for o in (await service.list_orders(user, acct)).orders}
    odd_fill, board_fill = orders[odd_buy.id].fill, orders[board_buy.id].fill
    assert odd_fill.price == board_fill.price == 100  # same rule, same slippage handling
    assert (odd_fill.shares, odd_fill.amount, odd_fill.commission) == (10, 1000, 1)
    assert (board_fill.shares, board_fill.amount, board_fill.commission) == (1000, 100_000, 142)
    assert orders[odd_buy.id].status == "filled" and orders[odd_buy.id].reserved_cash == 0
    assert (await service.list_accounts(user))[0].available_cash == 1_000_000 - 1000 - 1 - 100_142


async def test_odd_fill_cash_and_ledger_add_up() -> None:
    repo, _, service, jobs, user, acct = await setup()
    await service.place_order(user, acct, odd(shares=37, limit="100.5"))
    repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    fill = (await service.list_fills(user, acct)).fills[0]
    # 37 x 100.5 = 3,718.5 -> 3,719 (half up); fee floor(5.3) = 5
    assert (fill.price, fill.amount, fill.commission) == (100.5, 3719, 5)
    detail = await service.get_account(user, acct)
    assert detail.cash == 1_000_000 - 3719 - 5
    assert sum(e.amount for e in await repo.list_paper_ledger(acct, 0)) == detail.cash


async def test_an_unfilled_odd_order_expires_and_releases_its_reserve() -> None:
    repo, _, service, jobs, user, acct = await setup()
    repo.quotes_latest[SYM] = quote(SYM, 105, at(FRI, 9, 59))
    untouched = await service.place_order(user, acct, odd(shares=10, limit="95"))
    touched = await service.place_order(user, acct, odd(shares=20, limit="100"))
    assert (await service.list_accounts(user))[0].available_cash < 1_000_000
    repo.minute_bars[SYM] = [
        bar(SYM, at(FRI, 10, 5), 104, 104, 103, 104, official=True),
        bar(SYM, at(FRI, 11, 30), 101, 101, 99.9, 100, official=True),
        bar(SYM, at(FRI, 13, 24), 101, 101, 100.5, 101, official=True),
    ]
    stats = await jobs.reconcile(repo, at(FRI, 14, 41))
    assert stats.expired == 1
    orders = {o.id: o for o in (await service.list_orders(user, acct)).orders}
    assert orders[untouched.id].status == "expired" and orders[untouched.id].reserved_cash == 0
    assert orders[touched.id].status == "filled" and orders[touched.id].fill.shares == 20
    assert orders[touched.id].fill.price_source == "minute_bar"
    summary = (await service.list_accounts(user))[0]
    assert summary.working_orders == 0 and summary.available_cash == summary.cash
    again = await jobs.reconcile(repo, at(FRI, 14, 42))
    assert (again.expired, again.matched) == (0, 0)


async def test_a_queued_odd_order_waits_for_the_next_open() -> None:
    repo, _, service, jobs, user, acct = await setup(at(FRI, 20, 0))
    order = await service.place_order(user, acct, odd(shares=10, limit="101"))
    assert order.session_date == MON and order.status == "working"
    repo.quotes_latest[SYM] = quote(SYM, 103, at(MON, 9, 0, 30), open_=100)
    await jobs.tick(repo, at(MON, 9, 0, 31))
    filled = (await service.list_orders(user, acct)).orders[0]
    assert filled.status == "filled" and filled.fill.price_source == "open"


# --- selling in shares -------------------------------------------------------------


async def holding(shares_by_fill, *, day_trade=False):
    """An account holding the given buys, all booked Thursday."""
    repo, clock, service, jobs, user, acct = await setup(at(FRI, 10, 0), allow_day_trade=day_trade)
    for shares in shares_by_fill:
        await give(repo, acct, "buy", shares, "100", at(THU, 10, 0))
    return repo, clock, service, jobs, user, acct


async def test_positions_expose_lots_odd_shares_and_shares() -> None:
    repo, _, service, _, user, acct = await holding([1000, 50])
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.shares, position.lots, position.odd_shares) == (1050, 1, 50)
    assert position.available_shares == 1050


async def test_mixed_holding_sells_by_lot_then_odd_and_odd_then_lot() -> None:
    for first in ("lot", "odd"):
        repo, clock, service, jobs, user, acct = await holding([1000, 50])
        requests = {"lot": lot("sell", "limit", 1, "100"), "odd": odd("sell", 50, "100")}
        other = "odd" if first == "lot" else "lot"
        one = await service.place_order(user, acct, requests[first])
        two = await service.place_order(user, acct, requests[other])
        assert one.status == two.status == "working", first  # 1,050 covers both
        repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
        await jobs.tick(repo, at(FRI, 10, 0, 6))
        book = await load_book(repo, acct, 0)
        assert book.held(SYM) == 0, first
        sold = (await service.list_fills(user, acct)).fills
        assert sorted(f.shares for f in sold if f.side == "sell") == [50, 1000]


async def test_selling_never_oversells_across_units() -> None:
    repo, _, service, _, user, acct = await holding([1000, 50])
    a = await service.place_order(user, acct, odd("sell", 600, "100"))
    assert a.status == "working"
    b = await service.place_order(user, acct, odd("sell", 500, "100"))  # 1,050 - 600 = 450
    assert b.status == "rejected"
    assert "可賣股數不足" in b.reject_reason and "已掛賣出 600 股" in b.reject_reason
    c = await service.place_order(user, acct, lot("sell", "limit", 1, "100"))  # 450 < 1,000
    assert c.status == "rejected" and "可賣股數不足" in c.reject_reason
    d = await service.place_order(user, acct, odd("sell", 450, "100"))
    assert d.status == "working"
    e = await service.place_order(user, acct, odd("sell", 1, "100"))
    assert e.status == "rejected"
    position = (await service.get_account(user, acct)).positions[0]
    assert position.available_shares == 0
    await service.cancel_order(user, acct, a.id)  # frees 600
    f = await service.place_order(user, acct, odd("sell", 600, "100"))
    assert f.status == "working"


async def test_a_fill_that_would_oversell_is_voided_at_booking() -> None:
    repo, clock, service, jobs, user, acct = await holding([50])
    order = await service.place_order(user, acct, odd("sell", 50, "100"))
    # the holding disappears behind the order's back (e.g. another order filled first)
    await give(repo, acct, "sell", 50, "100", at(FRI, 10, 0, 1), unit="odd")
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
    stats = await jobs.tick(repo, at(FRI, 10, 0, 6))
    assert stats.rejected == 1
    stored = await repo.get_paper_order(order.id)
    assert stored.status == "rejected" and "持股不足" in stored.reject_reason


async def test_an_odd_sell_fill_books_normal_costs_and_realised_pnl() -> None:
    repo, _, service, jobs, user, acct = await holding([100])  # cost 10,000 + floor(14.25)
    await service.place_order(user, acct, odd("sell", 40, "100"))
    repo.quotes_latest[SYM] = quote(SYM, 105, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    fill = (await service.list_fills(user, acct)).fills[0]
    # sold at 104.5 (105 less one tick of slippage): 40 x 104.5 = 4,180; fee floor(5.96) = 5;
    # tax floor(12.54) = 12; removed cost round(10,014 x 40 / 100) = 4,006
    assert (fill.price, fill.amount, fill.commission, fill.tax) == (104.5, 4180, 5, 12)
    assert fill.day_trade is False and fill.realized_pnl == 4180 - 5 - 12 - 4006


# --- same-day rule -----------------------------------------------------------------


async def test_odd_lots_are_never_day_trades() -> None:
    for day_trade in (False, True):
        repo, clock, service, jobs, user, acct = await setup(allow_day_trade=day_trade)
        await service.place_order(user, acct, odd("buy", 50, "100"))
        repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 0, 5))
        await jobs.tick(repo, at(FRI, 10, 0, 6))
        sell = await service.place_order(user, acct, odd("sell", 50, "100"))
        assert sell.status == "rejected" and "當日買進 50 股不可賣出" in sell.reject_reason
        assert "今日買進的股數不可用零股賣出" in sell.reject_reason
        board_sell = await service.place_order(user, acct, lot("sell", "limit", 1, "100"))
        assert board_sell.status == "rejected"  # nothing like a lot to sell either


async def test_odd_sell_leaves_todays_board_buys_locked_even_with_day_trade_on() -> None:
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 1000, "100", at(THU, 10, 0))  # held since Thursday
    await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))  # bought today
    ok = await service.place_order(user, acct, odd("sell", 999, "100"))
    assert ok.status == "working"  # Thursday's 1,000 are free
    too_much = await service.place_order(user, acct, odd("sell", 2, "100"))
    assert too_much.status == "rejected"  # 1,000 + 999 reserved: today's lot stays locked
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    fill = (await service.list_fills(user, acct)).fills[0]
    assert fill.shares == 999 and fill.day_trade is False
    assert fill.tax == int(fill.amount * 0.003)  # the normal 0.3%, never the day-trade rate


async def test_board_day_trade_ignores_same_day_odd_buys() -> None:
    # day trading on: a board-lot sell after buying an odd lot today is not a day trade ...
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 1000, "100", at(THU, 10, 0))
    await give(repo, acct, "buy", 50, "100", at(FRI, 9, 30))
    await service.place_order(user, acct, lot("sell", "limit", 1, "100"))
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    sell = (await service.list_fills(user, acct)).fills[0]
    assert sell.day_trade is False and sell.tax == int(sell.amount * 0.003)
    # ... while a board-lot buy-then-sell on the same day still is
    repo, clock, service, jobs, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))
    await service.place_order(user, acct, lot("sell", "limit", 1, "100"))
    repo.quotes_latest[SYM] = quote(SYM, 101, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    sell = (await service.list_fills(user, acct)).fills[0]
    assert sell.day_trade is True and sell.tax == int(sell.amount * 0.0015)


async def test_odd_sell_estimate_has_no_day_trade_rate() -> None:
    repo, _, service, _, user, acct = await setup(allow_day_trade=True)
    await give(repo, acct, "buy", 100, "100", at(THU, 10, 0))
    preview = await service.preview(user, acct, odd("sell", 100, "100"))
    assert preview.ok and preview.estimated_tax == 30  # 10,000 x 0.3%


# --- valuation ---------------------------------------------------------------------


async def test_snapshots_and_equity_with_an_odd_holding() -> None:
    repo, clock, service, jobs, user, acct = await setup()
    repo.market_observations["TW"] = []
    await service.place_order(user, acct, odd("buy", 250, "100"))
    repo.quotes_latest[SYM] = quote(SYM, 100, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    repo.quotes_latest[SYM] = quote(SYM, 103, at(FRI, 13, 30))
    await jobs.tick(repo, at(FRI, 14, 50))
    snap = (await repo.list_paper_snapshots(acct, epoch=0))[0]
    cash = 1_000_000 - 25_000 - 35  # 250 x 100, fee floor(35.6)
    assert (snap.cash, snap.market_value, snap.equity) == (cash, 25_750, cash + 25_750)
    detail = await service.get_account(user, acct)
    assert detail.equity == detail.cash + detail.market_value == snap.equity
    assert detail.total_pnl == detail.realized_pnl + detail.unrealized_pnl
    assert detail.positions[0].unrealized_pnl == 25_750 - 25_035


# --- stock dividends ---------------------------------------------------------------


async def test_bonus_shares_can_be_sold_through_an_odd_lot_order() -> None:
    repo, clock, service, jobs, user, acct = await setup(at(FRI, 10, 0))
    await give(repo, acct, "buy", 1000, "100", at(FRI, 9, 30))  # cost 100,000 + 142
    await repo.upsert_dividend_events([event(MON, stock=0.05)])
    await jobs.tick(repo, at(MON, 8, 5))  # ex-date: +50 bonus shares at zero cost
    clock.now = at(MON, 9, 30)
    position = (await service.get_account(user, acct)).positions[0]
    assert (position.shares, position.lots, position.odd_shares) == (1050, 1, 50)
    # a board-lot order cannot take the 50 bonus shares ...
    too_many = await service.place_order(user, acct, lot("sell", "limit", 2, "100"))
    assert too_many.status == "rejected"
    # ... an odd-lot order can
    repo.quotes_latest[SYM] = quote(SYM, 100, at(MON, 9, 29), reference=100)
    sell = await service.place_order(user, acct, odd("sell", 50, "100"))
    assert sell.status == "working"
    repo.quotes_latest[SYM] = quote(SYM, 101, at(MON, 9, 31), reference=100)
    await jobs.tick(repo, at(MON, 9, 31, 1))
    fill = (await service.list_fills(user, acct)).fills[0]
    # 50 x 100.5 = 5,025; fee floor(7.16) = 7; tax floor(15.07) = 15; net 5,003.
    # Moving average: removed cost round(100,142 x 50 / 1,050) = 4,769 -> realised 234.
    assert (fill.shares, fill.price, fill.amount, fill.commission, fill.tax) == (
        50,
        100.5,
        5025,
        7,
        15,
    )
    assert fill.realized_pnl == 5003 - 4769 == 234
    detail = await service.get_account(user, acct)
    pos = detail.positions[0]
    assert (pos.shares, pos.lots, pos.odd_shares) == (1000, 1, 0)
    assert pos.cost_basis == 100_142 - 4769 == 95_373
    assert detail.realized_pnl == 234
    assert detail.total_pnl == detail.realized_pnl + detail.unrealized_pnl + detail.dividend_income
    book = await load_book(repo, acct, 0)
    assert book.positions[SYM].cost == 95_373


# --- rules text and storage twin --------------------------------------------------


def test_rules_carry_the_odd_lot_block_and_the_simulation_note() -> None:
    rules = paper_rules(1, 3)
    assert rules["odd_lot"] == {
        "enabled": True,
        "min_shares": 1,
        "max_shares": 999,
        "min_commission": 1,
        "order_types": ["limit"],
        "note": "零股以整股成交價模擬撮合；實際零股行情可能略有不同。",
    }
    assert rules["min_commission"] == 20  # board lots keep NT$20
    assert paper_rules(1, 3, 5)["odd_lot"]["min_commission"] == 5
    assert any("盤中零股" in note for note in rules["notes"])


async def test_the_memory_twin_enforces_the_unit_check() -> None:
    repo = await market_repo()
    now = at(FRI, 10, 0)
    base = {
        "account_id": uuid4(),
        "symbol": SYM,
        "name": "台泥",
        "side": "buy",
        "session_date": FRI,
        "created_at": now,
        "updated_at": now,
    }
    bad = [
        {"order_type": "limit", "unit": "odd", "lots": 1, "shares": 5},
        {"order_type": "limit", "unit": "odd", "lots": 0, "shares": 1000},
        {"order_type": "limit", "unit": "odd", "lots": 0, "shares": 0},
        {"order_type": "market", "unit": "odd", "lots": 0, "shares": 5},
        {"order_type": "market", "unit": "lot", "lots": 2, "shares": 1000},
        {"order_type": "market", "unit": "lot", "lots": 0, "shares": 0},
    ]
    for extra in bad:
        with pytest.raises(ValueError):
            await repo.add_paper_order(PaperOrderRecord(**base, **extra))
    await repo.add_paper_order(
        PaperOrderRecord(**base, order_type="limit", unit="odd", lots=0, shares=999)
    )
    await repo.add_paper_order(PaperOrderRecord(**base, order_type="market", lots=3))


def test_a_board_lot_record_derives_its_shares() -> None:
    record = PaperOrderRecord(
        account_id=uuid4(),
        symbol=SYM,
        name="台泥",
        side="buy",
        order_type="market",
        lots=4,
        session_date=FRI,
        created_at=at(FRI, 10),
        updated_at=at(FRI, 10),
    )
    assert (record.unit, record.shares) == ("lot", 4000)
