"""規則追蹤帳戶: the mirror of the playbook's trades (in memory, fixed clock, no network).

Ledger trades are written straight into the record; fills come from the real matcher.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from paper_support import FRI, MON, THU, TUE, FakeDemand, at, bar, stock_row
from test_paper_dividends import event
from test_playbook_contract import ACTIVE_RULEBOOK

from quant_signal.application.paper_actions import load_book
from quant_signal.application.paper_jobs import PaperJobs
from quant_signal.application.paper_trading import PaperService
from quant_signal.application.playbook_paper import (
    SYSTEM_USER_SUB,
    PlaybookPaperMirror,
    order_key,
)
from quant_signal.domain.paper import (
    AccountCreate,
    AccountFollow,
    OrderRequest,
    PaperAccountRecord,
    PaperPlaybookOrderRecord,
)
from quant_signal.domain.playbook import PlaybookTradeRecord, Rulebook
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
RULEBOOK = Rulebook.model_validate(ACTIVE_RULEBOOK)
# 2.5% of 1,000,000 = 25,000: CHEAP gives 1 lot + 250 odd, MID 250 odd, DEAR none.
CHEAP, MID, DEAR, OTHER = "1101.TW", "2330.TW", "3008.TW", "2002.TW"
PRICES = {CHEAP: 20.0, MID: 100.0, DEAR: 30_000.0, OTHER: 100.0}
EVENING = at(THU, 20)


class World:
    def __init__(self, repo: MemoryQuantRepository, **settings) -> None:
        self.repo = repo
        self.settings = Settings(_env_file=None, **{"playbook_paper_slot_pct": 2.5, **settings})
        self.closes: dict[str, float] = {}

    async def day(self, day: date, prices: dict[str, float] | None = None) -> None:
        rows = []
        for symbol, close in (prices or PRICES).items():
            before = self.closes.get(symbol, close)
            rows.append(stock_row(symbol, day, close=close, name=symbol, change=close - before))
            self.closes[symbol] = close
        await self.repo.upsert_market_stock_days(rows)

    async def run(self, now=EVENING):
        mirror = PlaybookPaperMirror(self.repo, self.settings, rulebooks=[RULEBOOK])
        return await mirror.run(now)

    async def trade(self, symbol=MID, **changes) -> PlaybookTradeRecord:
        values = {
            "id": uuid4(),
            "rulebook_id": RULEBOOK.id,
            "version": 1,
            "setup": "surprise",
            "symbol": symbol,
            "name": symbol,
            "review_date": THU,
            "book": "live",
            "state": "pending",
            "signal_date": THU,
            "rulebook": ACTIVE_RULEBOOK,
            "evidence": {"rank": 1},
            "promised_odds": None,
        }
        record = PlaybookTradeRecord.model_validate({**values, **changes})
        assert await self.repo.add_playbook_trade(record)
        return record

    def change(self, trade: PlaybookTradeRecord, **changes) -> None:
        stored = self.repo.playbook_trades[trade.id]
        self.repo.playbook_trades[trade.id] = stored.model_copy(update=changes)

    async def account(self, mode="rule") -> PaperAccountRecord:
        found = await self.repo.list_site_paper_accounts()
        return next(a for a in found if a.follow == f"{RULEBOOK.id}:{mode}")

    async def orders(self, mode="rule", status=None):
        account = await self.account(mode)
        found, _ = await self.repo.list_paper_orders(
            account.id,
            statuses=None if status is None else [status],
            epoch=None,
            limit=100,
            offset=0,
        )
        return sorted(found, key=lambda o: (o.created_at, o.symbol, o.side, o.unit))

    async def rows(self, mode="rule") -> list[PaperPlaybookOrderRecord]:
        account = await self.account(mode)
        return await self.repo.list_paper_playbook_orders(account.id, account.epoch)

    async def held(self, symbol, mode="rule") -> int:
        account = await self.account(mode)
        fills = await self.repo.list_paper_fills(account.id, epoch=account.epoch)
        return sum(f.shares if f.side == "buy" else -f.shares for f in fills if f.symbol == symbol)

    async def session(self, day: date, prices: dict[str, float]) -> None:
        """A session trades at ``prices`` and closes: bars, official rows, reconcile."""
        for symbol, price in prices.items():
            self.repo.minute_bars.setdefault(symbol, []).append(
                bar(symbol, at(day, 9, 0), price, price, price, price, official=True)
            )
            self.repo.minute_bars[symbol].append(
                bar(symbol, at(day, 13, 29), price, price, price, price, official=True)
            )
        await self.day(day, {**self.closes, **prices})
        # The record saw it too.
        for trade in list(self.repo.playbook_trades.values()):
            if trade.state == "pending":
                self.change(trade, progress={**trade.progress, "last_day": day.isoformat()})
        await PaperJobs().reconcile(self.repo, at(day + timedelta(days=1), 8))


async def world(**settings) -> World:
    w = World(MemoryQuantRepository(), **settings)
    for day in (date(2026, 11, 25), THU):
        await w.day(day)
    return w


def shape(orders):
    return [(o.symbol, o.side, o.unit, o.shares, o.limit_price and float(o.limit_price))
            for o in orders]


# --- accounts -----------------------------------------------------------------------


async def test_the_accounts_are_created_once() -> None:
    w = await world()
    await w.run()
    await w.run(at(FRI, 20))
    accounts = await w.repo.list_site_paper_accounts()
    assert sorted(a.follow for a in accounts) == [
        "quarter_line_lists:ignore_gate",
        "quarter_line_lists:rule",
    ]
    assert sorted(a.name for a in accounts) == [
        "規則追蹤｜不看大盤（對照）",
        "規則追蹤｜照大盤規則",
    ]
    assert all(a.initial_cash == 1_000_000 and a.is_site_account for a in accounts)
    system = w.repo.users[await w.repo.get_system_user_id(SYSTEM_USER_SUB)]
    assert not system.is_active and system.email == "playbook@system.invalid"
    assert len(w.repo.users) == 1 and {a.user_id for a in accounts} == {system.id}
    assert [await w.repo.paper_cash(a.id, 0) for a in accounts] == [1_000_000] * 2
    # A second account with the same follow key is refused by the repository itself.
    clone = accounts[0].model_copy(update={"id": uuid4(), "name": "x"})
    assert await w.repo.create_paper_account(clone, max_accounts=100) == "duplicate"


def test_follow_keys_read_back() -> None:
    follow = AccountFollow.parse("quarter_line_lists:ignore_gate")
    assert (follow.rulebook_id, follow.mode, follow.label) == (
        "quarter_line_lists",
        "ignore_gate",
        "不看大盤（對照）",
    )
    assert AccountFollow.parse(None) is None and AccountFollow.parse("x:nothing") is None


@pytest.mark.parametrize(
    "off", ["playbook_paper_enabled", "paper_trading_enabled", "playbook_enabled"]
)
async def test_switched_off_nothing_happens(off) -> None:
    w = await world(**{off: False})
    await w.trade()
    await w.run()
    assert await w.repo.list_site_paper_accounts() == []


async def test_nothing_happens_during_the_session() -> None:
    w = await world()
    await w.run(at(FRI, 10))
    assert await w.repo.list_site_paper_accounts() == []


# --- buying -------------------------------------------------------------------------


async def test_a_pending_signal_is_ordered_for_the_next_session() -> None:
    w = await world()
    await w.trade(CHEAP)
    await w.trade(MID, book="blocked")
    stats = await w.run()
    cheap = [(CHEAP, "buy", "lot", 1000, None), (CHEAP, "buy", "odd", 250, 22.0)]
    assert shape(await w.orders("rule")) == cheap
    assert shape(await w.orders("ignore_gate")) == [*cheap, (MID, "buy", "odd", 250, 110.0)]
    assert (stats.accounts, stats.buys_placed, stats.errors) == (2, 5, 0)
    orders = await w.orders("rule")
    assert {(o.session_date, o.source, o.status) for o in orders} == {
        (FRI, "playbook", "working")
    }
    rows = await w.rows()
    assert {r.status for r in rows} == {"placed"}
    assert sorted(o.note for o in orders) == sorted(order_key(r) for r in rows)
    # Again, later that evening and before the open: nothing new.
    for now in (EVENING + timedelta(minutes=30), at(FRI, 8)):
        assert (await w.run(now)).buys_placed == 0
    assert len(await w.orders("ignore_gate")) == 3


async def test_an_account_does_not_buy_into_positions_older_than_itself() -> None:
    w = await world()
    await w.day(FRI)
    await w.trade(CHEAP, state="open", signal_date=date(2026, 11, 25), entry_date=THU)
    await w.run(at(FRI, 20))  # the accounts open on FRI; the record entered on THU
    assert await w.orders() == [] and await w.rows() == []


async def test_an_account_opened_on_a_day_off_buys_the_list_still_waiting() -> None:
    w = await world()
    await w.day(FRI)
    await w.trade(MID, signal_date=FRI, progress={"last_day": FRI.isoformat()})
    saturday = FRI + timedelta(days=1)
    await w.run(at(saturday, 10))  # first run ever: the accounts are younger than the signal
    account = await w.account()
    assert account.created_at.date() >= saturday
    assert [(o.symbol, o.session_date) for o in await w.orders()] == [(MID, MON)]


async def test_catch_up_only_for_an_entry_of_the_latest_session() -> None:
    w = await world()
    await w.run()  # the accounts exist from THU on
    await w.day(FRI)
    await w.trade(MID, state="open", entry_date=FRI)
    await w.trade(CHEAP, state="open", entry_date=THU)
    await w.run(at(FRI, 20))
    assert [(o.symbol, o.session_date) for o in await w.orders()] == [(MID, MON)]


async def test_size_follows_equity_and_the_slot_share() -> None:
    w = await world(playbook_paper_initial_cash=2_000_000, playbook_paper_slot_pct=10)
    await w.trade(MID)
    await w.run()
    assert shape(await w.orders()) == [(MID, "buy", "lot", 2000, None)]


async def test_a_price_above_the_slot_is_skipped_for_good() -> None:
    w = await world()
    await w.trade(DEAR)
    stats = await w.run()
    assert stats.skipped == {"price_above_slot": 2}
    assert [(r.status, r.reason, r.shares, r.order_id) for r in await w.rows()] == [
        ("skipped", "price_above_slot", 0, None)
    ]
    assert (await w.run(at(FRI, 20))).skipped == {} and await w.orders() == []


async def test_without_cash_the_cheaper_ones_still_get_a_turn() -> None:
    # 100,000 and 20% a slot: each reserve is about 22,000, so under 12,000 is left for the
    # fifth; the sixth buys one share that costs less than that.
    w = await world(playbook_paper_initial_cash=100_000, playbook_paper_slot_pct=20)
    symbols = [f"11{n:02d}.TW" for n in range(10, 16)]
    await w.day(THU, {**dict.fromkeys(symbols[:5], 20.0), symbols[5]: 10_500.0})
    for rank, symbol in enumerate(symbols):
        await w.trade(symbol, evidence={"rank": rank})
    stats = await w.run()
    assert stats.skipped == {"no_cash": 2}  # the fifth, in each account
    assert [o.symbol for o in await w.orders()] == [*symbols[:4], symbols[5]]
    assert all(o.status == "working" for o in await w.orders())
    assert [r.reason for r in await w.rows() if r.status == "skipped"] == ["no_cash"]


async def test_a_limit_up_buy_is_retried_for_three_sessions() -> None:
    w = await world()
    await w.run(at(date(2026, 11, 25), 20))
    trade = await w.trade(MID)
    price, now = 100.0, EVENING
    for day in (FRI, MON, TUE):
        await w.run(now)
        price = {100.0: 110.0, 110.0: 121.0, 121.0: 133.0}[price]  # opens locked limit-up
        await w.session(day, {MID: price})
        now = at(day, 20)
    await w.run(now)
    orders = await w.orders()
    assert [o.status for o in orders] == ["expired"] * 3
    assert [o.session_date for o in orders] == [FRI, MON, TUE]
    assert sorted(r.attempt for r in await w.rows() if r.trade_id == trade.id) == [1, 2, 3]


@pytest.mark.parametrize("change", [{"state": "unfilled"}, {"state": "void"},
                                    {"signal_date": None}])
async def test_a_buy_no_longer_wanted_is_cancelled(change) -> None:
    w = await world()
    trade = await w.trade(MID)
    await w.run()
    w.change(trade, **change)
    stats = await w.run(EVENING + timedelta(hours=1))
    assert stats.cancelled == 2
    assert [o.status for o in await w.orders()] == ["cancelled"]


async def test_the_comparison_takes_one_of_twin_trades() -> None:
    w = await world()
    await w.trade(MID)
    await w.trade(MID, book="blocked", review_date=date(2026, 11, 20))
    stats = await w.run()
    assert len(await w.orders("ignore_gate")) == 1 and stats.skipped == {"duplicate": 1}
    assert [r.reason for r in await w.rows("ignore_gate") if r.status == "skipped"] == [
        "duplicate"
    ]


# --- selling ------------------------------------------------------------------------


async def bought(symbol=CHEAP, **settings):
    w = await world(**settings)
    trade = await w.trade(symbol)
    await w.run()
    await w.session(FRI, {symbol: PRICES[symbol]})
    w.change(trade, state="open", entry_date=FRI)
    return w, trade


async def test_an_exit_order_sells_everything() -> None:
    w, trade = await bought()
    assert await w.held(CHEAP) == 1250
    assert (await w.run(at(FRI, 20))).sells_placed == 0
    w.change(trade, progress={"order": {"kind": "rank_drop", "fraction": 1.0}})
    stats = await w.run(at(FRI, 21))
    sells = [o for o in await w.orders() if o.side == "sell"]
    assert shape(sells) == [
        (CHEAP, "sell", "lot", 1000, None),
        (CHEAP, "sell", "odd", 250, 18.0),
    ]
    assert stats.sells_placed == 4  # both accounts
    assert (await w.run(at(FRI, 22))).sells_placed == 0
    await w.session(MON, {CHEAP: 21.0})
    assert await w.held(CHEAP) == 0
    w.change(trade, state="closed", progress={})
    assert (await w.run(at(MON, 20))).sells_placed == 0
    assert len(await w.orders()) == 4


async def test_a_sell_locked_at_limit_down_is_tried_again() -> None:
    w, trade = await bought(MID)
    w.change(trade, state="closed")
    await w.run(at(FRI, 20))
    await w.session(MON, {MID: 90.0})
    assert await w.held(MID) == 250
    await w.run(at(MON, 20))
    assert [(o.session_date, o.status) for o in await w.orders() if o.side == "sell"] == [
        (MON, "expired"),
        (TUE, "working"),
    ]


async def test_a_partial_exit_is_sold_once() -> None:
    w, trade = await bought(MID)
    ordered = {"order": {"kind": "take_profit", "fraction": 0.5}}
    w.change(trade, progress=ordered)
    await w.run(at(FRI, 20))
    await w.session(MON, {MID: 100.0})
    assert await w.held(MID) == 125
    # The record has not executed its order yet: nothing more to do.
    assert (await w.run(at(MON, 20))).sells_placed == 0
    # Nor once it has.
    w.change(trade, progress={"sales": [{"day": MON.isoformat(), "fraction": 0.5}]})
    assert (await w.run(at(MON, 21))).sells_placed == 0


async def test_a_partial_sale_already_in_the_record_is_caught_up() -> None:
    w, trade = await bought(MID)
    w.change(trade, progress={"sales": [{"day": FRI.isoformat(), "fraction": 0.3}]})
    await w.run(at(FRI, 20))
    assert [o.shares for o in await w.orders() if o.side == "sell"] == [75]


# --- recovery -----------------------------------------------------------------------


async def test_a_reserved_row_without_an_order_is_placed_again() -> None:
    w = await world()
    trade = await w.trade(MID)
    await w.run()
    account = await w.account()
    w.repo.paper.playbook_orders.clear()
    w.repo.paper.orders.clear()
    stuck = PaperPlaybookOrderRecord(
        account_id=account.id,
        trade_id=trade.id,
        side="buy",
        attempt=1,
        unit="odd",
        shares=250,
        session_date=FRI,
        status="placing",
        created_at=EVENING,
    )
    assert await w.repo.add_paper_playbook_orders([stuck])
    await w.run(at(FRI, 8))
    rows = await w.rows()
    assert [(r.status, r.attempt) for r in rows] == [("placed", 1)] and rows[0].id != stuck.id
    assert len(await w.orders()) == 1


async def test_a_placed_order_is_found_again_by_its_note() -> None:
    w = await world()
    await w.trade(MID)
    await w.run()
    (row,) = await w.rows()
    await w.repo.update_paper_playbook_order(row.id, status="placing", order_id=None, reason=None)
    stats = await w.run(at(FRI, 8))
    assert stats.recovered == 1 and stats.buys_placed == 0
    assert [(r.status, r.order_id) for r in await w.rows()] == [("placed", row.order_id)]
    assert len(await w.orders()) == 1


async def test_half_a_pair_is_completed(monkeypatch) -> None:
    w = await world()
    await w.trade(CHEAP)
    real = PaperService.place_order
    calls = []

    async def crash_on_the_odd_part(self, user_id, account_id, request, *, source=None):
        calls.append(request.unit)
        if request.unit == "odd":
            raise RuntimeError("stopped")
        return await real(self, user_id, account_id, request, source=source)

    monkeypatch.setattr(PaperService, "place_order", crash_on_the_odd_part)
    assert (await w.run()).errors == 2
    monkeypatch.setattr(PaperService, "place_order", real)
    stats = await w.run(EVENING + timedelta(minutes=30))
    assert stats.recovered == 2
    assert [o.unit for o in await w.orders()] == ["lot", "odd"]
    assert {r.status for r in await w.rows()} == {"placed"}


async def test_one_trade_failing_does_not_stop_the_rest(monkeypatch) -> None:
    w = await world()
    await w.trade(MID, evidence={"rank": 1})
    await w.trade(OTHER, evidence={"rank": 2})
    real = PaperService.place_order

    async def fail_one(self, user_id, account_id, request, *, source=None):
        if request.symbol == MID:
            raise RuntimeError("boom")
        return await real(self, user_id, account_id, request, source=source)

    monkeypatch.setattr(PaperService, "place_order", fail_one)
    stats = await w.run()
    assert stats.errors == 2
    assert [o.symbol for o in await w.orders()] == [OTHER]


async def test_overlapping_runs_order_once(monkeypatch) -> None:
    w = await world()
    await w.trade(MID)
    real, others = PaperService.place_order, []

    async def meanwhile(self, user_id, account_id, request, *, source=None):
        others.append(await w.run())  # another container's run, while the row is reserved
        return await real(self, user_id, account_id, request, source=source)

    monkeypatch.setattr(PaperService, "place_order", meanwhile)
    stats = await w.run()
    assert stats.buys_placed == 2 and [o.accounts for o in others] == [0, 0]
    for mode in ("rule", "ignore_gate"):
        assert len(await w.orders(mode)) == 1
        assert [r.status for r in await w.rows(mode)] == ["placed"]
    monkeypatch.setattr(PaperService, "place_order", real)
    assert (await w.run(at(FRI, 8))).accounts == 2  # the lock was given back


async def test_even_without_the_lock_a_key_gets_one_order(monkeypatch) -> None:
    w = await world()
    await w.trade(MID)
    real, nested = PaperService.place_order, []

    async def meanwhile(self, user_id, account_id, request, *, source=None):
        if not nested:
            nested.append(True)
            w.repo.paper.mirror_running = False
            await w.run()
        return await real(self, user_id, account_id, request, source=source)

    monkeypatch.setattr(PaperService, "place_order", meanwhile)
    assert (await w.run()).errors == 1  # the second order of the key is refused
    monkeypatch.setattr(PaperService, "place_order", real)
    await w.run(at(FRI, 8))
    for mode in ("rule", "ignore_gate"):
        (order,) = await w.orders(mode)
        assert [(r.status, r.order_id) for r in await w.rows(mode)] == [("placed", order.id)]


@pytest.mark.parametrize("side", ["buy", "sell"])
async def test_a_fill_booked_while_the_run_reads_is_not_ordered_again(monkeypatch, side) -> None:
    w = await world()
    trade = await w.trade(MID)
    await w.run()
    day, next_day = FRI, MON
    if side == "sell":
        await w.session(FRI, {MID: 100.0})
        w.change(trade, state="open", progress={"order": {"kind": "x", "fraction": 1.0}})
        await w.run(at(FRI, 20))
        day, next_day = MON, TUE
    before = len(await w.orders())
    for moment in (at(day, 9), at(day, 13, 29)):
        w.repo.minute_bars.setdefault(MID, []).append(
            bar(MID, moment, 100, 100, 100, 100, official=True)
        )
    await w.day(day)
    real, done = w.repo.list_paper_fills, []

    async def fills(*args, **kwargs):
        found = await real(*args, **kwargs)
        if not done:
            done.append(True)
            await PaperJobs().reconcile(w.repo, at(next_day, 8))
        return found

    monkeypatch.setattr(w.repo, "list_paper_fills", fills)
    await w.run(at(day, 14, 45))
    orders = await w.orders()
    assert len(orders) == before and orders[-1].status == "filled"


async def test_a_signal_from_before_an_outage_is_not_bought() -> None:
    w = await world()
    await w.run()
    trade = await w.trade(MID, progress={"last_day": THU.isoformat()})
    await w.run(at(date(2026, 12, 4), 8))  # down since FRI, the record still at THU
    assert await w.orders() == [] and await w.rows() == []
    # One session behind is the data still on its way: FRI's entry is caught up on MON.
    await w.run(at(MON, 8))
    assert [(o.symbol, o.session_date) for o in await w.orders()] == [(MID, MON)]
    assert trade.signal_date == THU


@pytest.mark.parametrize("opens_at", [0, 1])
async def test_a_run_stops_when_the_session_opens(monkeypatch, opens_at) -> None:
    w = await world()
    await w.run()
    await w.trade(MID, evidence={"rank": 1})
    await w.trade(OTHER, evidence={"rank": 2})
    times = {"now": at(FRI, 8, 58)}
    real = PlaybookPaperMirror._prices
    seen = []

    async def slow(self, run, symbol):
        if len(seen) == opens_at:
            times["now"] = at(FRI, 9, 5)
        seen.append(symbol)
        return await real(self, run, symbol)

    monkeypatch.setattr(PlaybookPaperMirror, "_prices", slow)
    mirror = PlaybookPaperMirror(
        w.repo, w.settings, lambda: times["now"], rulebooks=[RULEBOOK]
    )
    stats = await mirror.run(times["now"])
    assert (stats.buys_placed, stats.errors) == (opens_at, 0)
    everything = [*await w.orders("rule"), *await w.orders("ignore_gate")]
    assert len(everything) == opens_at
    assert all(o.created_at < at(FRI, 9) for o in everything)
    assert all(r.status == "placed" for r in await w.rows())


# --- stock dividends ----------------------------------------------------------------


async def holding(w: World, symbol=MID, mode="rule") -> int:
    account = await w.account(mode)
    return (await load_book(w.repo, account.id, account.epoch)).held(symbol)


async def bonus(w: World, day: date, symbol=MID) -> None:
    """100%: each share held gives one more."""
    await w.repo.upsert_dividend_events([event(day, stock=1.0, symbol=symbol)])
    await PaperJobs().apply_corporate_actions(w.repo, at(day, 8, 5))


async def test_dividend_shares_booked_after_the_exit_order_are_sold_too() -> None:
    w, trade = await bought(MID)
    w.change(trade, progress={"order": {"kind": "x", "fraction": 1.0}})
    await w.run(at(FRI, 20))
    await bonus(w, MON)
    assert (await w.run(at(MON, 8, 30))).sells_placed == 0  # one attempt a session
    await w.session(MON, {MID: 95.0})
    w.change(trade, state="closed", progress={})
    assert await holding(w) == 250
    assert (await w.run(at(MON, 20))).sells_placed == 2
    assert (await w.run(at(MON, 21))).sells_placed == 0
    await w.session(TUE, {MID: 95.0})
    assert await holding(w) == 0
    assert (await w.run(at(TUE, 20))).sells_placed == 0
    assert sorted(r.attempt for r in await w.rows() if r.side == "sell") == [1, 2]


async def test_dividend_shares_go_with_one_exit_and_leave_the_other_trade_alone() -> None:
    w = await world()
    trades = [await w.trade(MID, setup=setup) for setup in ("a", "b", "c")]
    await w.run()
    await w.session(FRI, {MID: 100.0})
    for trade in trades:
        w.change(trade, state="open", entry_date=FRI)
    await bonus(w, MON)
    await w.session(MON, {MID: 95.0})
    assert await holding(w) == 1500
    for trade in trades[:2]:
        w.change(trade, state="closed")
    await w.run(at(MON, 20))
    sells = [o for o in await w.orders() if o.side == "sell"]
    assert sum(o.shares for o in sells) == 1250  # two trades and all 750 dividend shares
    assert (await w.run(at(MON, 21))).sells_placed == 0
    await w.session(TUE, {MID: 95.0})
    assert await holding(w) == 250
    assert (await w.run(at(TUE, 20))).sells_placed == 0  # the third trade is still open


# --- what users keep ----------------------------------------------------------------


async def test_users_orders_and_positions_come_before_the_site_ones() -> None:
    w = await world()
    await w.trade(MID)
    await w.run()
    service = PaperService(w.repo, clock=lambda: at(FRI, 8))
    user = uuid4()
    mine = await service.create_account(user, AccountCreate(name="mine"))
    await service.place_order(
        user, mine.id, OrderRequest(symbol=OTHER, side="buy", order_type="market", lots=1)
    )
    working = await w.repo.list_working_paper_orders()
    demand = FakeDemand(10)
    admitted = await PaperJobs(demand=demand, demand_max=1).register_demand(
        w.repo, working, at(FRI, 8, 55)
    )
    assert admitted == [OTHER]
    assert [a.id for a in await w.repo.list_paper_accounts(user)] == [mine.id]
    await w.session(FRI, {MID: 100.0, OTHER: 100.0})
    held = await w.repo.list_open_position_symbols()
    assert list(held.items()) == [(OTHER, True), (MID, False)]


async def test_a_full_demand_set_frees_the_site_symbols_for_a_user() -> None:
    w = await world()
    await w.trade(MID)
    await w.run()

    class Leases(FakeDemand):
        asked: set[str] = set()

        async def admit(self, symbol: str) -> bool:
            self.asked.add(symbol)
            return await super().admit(symbol)

        def expire(self) -> None:
            self.symbols &= self.asked | {"viewer"}
            self.asked = set()

    demand = Leases(2, ("viewer",))
    jobs = PaperJobs(demand=demand)

    async def ask(minute):
        working = await w.repo.list_working_paper_orders()
        return await jobs.register_demand(w.repo, working, at(FRI, 8, minute))

    assert await ask(50) == [MID]
    service = PaperService(w.repo, clock=lambda: at(FRI, 8, 51))
    user = uuid4()
    mine = await service.create_account(user, AccountCreate(name="mine"))
    await service.place_order(
        user, mine.id, OrderRequest(symbol=OTHER, side="buy", order_type="market", lots=1)
    )
    demand.asked = set()
    assert await ask(52) == []  # full: the site's lease is not renewed
    demand.expire()
    assert await ask(53) == [OTHER]


# --- the schema and the deployment --------------------------------------------------


def test_the_migration_follows_the_playbook_one_and_undoes_itself() -> None:
    text = (ROOT / "migrations/versions/0042_playbook_paper.py").read_text(encoding="utf-8")
    assert 'revision: str = "0042_playbook_paper"' in text
    assert 'down_revision: str | None = "0041_playbook"' in text
    up, down = text.split("def upgrade()")[1].split("def downgrade()")
    for created, dropped in (
        ("add_column", "drop_column"),
        ("create_table", "drop_table"),
    ):
        assert up.count(f"op.{created}(") == down.count(f"op.{dropped}(") == 1
    for index in ("uq_paper_accounts_follow", "uq_paper_orders_playbook_note"):
        assert index in up and index in down
    assert len(re.findall(r"\bsa\.Column\(", up)) == 1 + 13


@pytest.mark.parametrize(
    "path",
    ["docker-compose.yml", "docker-compose.coolify.yml"]
    + [f"deploy/coolify/split/{n}.yml" for n in ("api", "mcp", "worker", "quotes")],
)
def test_every_service_with_the_playbook_gets_the_switch(path) -> None:
    services = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"]
    environments = [s.get("environment") or {} for s in services.values()]
    with_playbook = [e for e in environments if "PLAYBOOK_ENABLED" in e]
    assert with_playbook
    assert all(
        e["PLAYBOOK_PAPER_ENABLED"] == "${PLAYBOOK_PAPER_ENABLED:-true}" for e in with_playbook
    )
