"""規則追蹤帳戶: the playbook's trades mirrored into site-owned paper accounts.

``PlaybookPaperMirror.run`` follows ``PlaybookLedger``: outside the trading session it reads
what the record says about each trade and places ordinary paper orders for the next session,
so the existing matcher fills them near the open. Note the difference from the record, which
books the close of that session. Nothing is backdated, and there is no broker call.

Every run derives what to do from stored rows alone, so it is safe to repeat, to restart and
to skip days. An order is reserved in ``paper_playbook_orders`` before it is placed and
carries the row's key as its note, which is how a crash between the two is repaired. Only one
run goes at a time over all processes: recovery takes a reserved row without an order for a
crash, which it would not be while another run is still placing it.

Two accounts per active rulebook: ``rule`` follows the live book; ``ignore_gate`` the live and
blocked books (what the market rule kept out, bought anyway).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from math import floor
from uuid import UUID

from quant_signal.application.paper_market import load_market, price_info
from quant_signal.application.paper_trading import (
    NO_LIMIT_RESERVE_FACTOR,
    PaperConflict,
    PaperService,
)
from quant_signal.application.playbook import packaged_rulebooks
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.paper import (
    FOLLOW_LABELS,
    AccountFollow,
    FollowMode,
    OrderRequest,
    OrderUnit,
    PaperAccountRecord,
    PaperOrderRecord,
    PaperPlaybookOrderRecord,
    Side,
    follow_key,
)
from quant_signal.domain.playbook import Book, PlaybookTradeRecord, Rulebook
from quant_signal.domain.tw_trading import (
    BOARD_LOT,
    price_limit_pct_for,
    round_to_tick_down,
    round_to_tick_up,
)
from quant_signal.quant.paper_calendar import (
    SESSION_CLOSE,
    is_trading_day,
    local,
    local_date,
    matcher_open,
    previous_trading_day,
    session_for_order,
)
from quant_signal.quant.paper_matching import limits_for_symbol, resolve_reference, symbol_is_etf
from quant_signal.settings import Settings

logger = logging.getLogger(__name__)

D = Decimal
SYSTEM_USER_SUB = "system:playbook"
SYSTEM_USER_EMAIL = "playbook@system.invalid"
SYSTEM_USER_NAME = "規則追蹤"
MODES: tuple[FollowMode, ...] = ("rule", "ignore_gate")
BOOKS: dict[FollowMode, tuple[Book, ...]] = {"rule": ("live",), "ignore_gate": ("live", "blocked")}
MAX_BUY_ATTEMPTS = 3
# Skips that are never looked at again; the others are retried by the next run.
FINAL_SKIPS = frozenset({"duplicate", "price_above_slot"})
FINISHED_STATES = ("closed", "void", "unfilled")
_EVERYTHING = 0.999  # an exit of this share or more sells the whole position
_NO_CAP = 10_000  # the per-user account limit does not apply to the system user


def order_key(row: PaperPlaybookOrderRecord) -> str:
    """The order's note: it identifies the row it was placed for."""
    return f"playbook:{row.trade_id}:{row.side}:{row.attempt}:{row.unit}"


class _SessionOpened(Exception):
    """The market opened during the run: whatever is left waits for the next one."""


def latest_finished_session(now: datetime) -> date:
    moment = local(now)
    day = moment.date()
    if is_trading_day(day) and moment.time() >= SESSION_CLOSE:
        return day
    return previous_trading_day(day)


@dataclass
class MirrorStats:
    accounts: int = 0
    buys_placed: int = 0  # orders, a board-lot and an odd-lot one count as two
    sells_placed: int = 0
    cancelled: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    recovered: int = 0
    errors: int = 0

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


@dataclass
class _Position:
    """What one account has done about one trade, from the stored rows, orders and fills."""

    bought: int = 0
    sold: int = 0
    buys: list[PaperOrderRecord] = field(default_factory=list)  # working
    sells: list[PaperOrderRecord] = field(default_factory=list)  # working
    rows: list[PaperPlaybookOrderRecord] = field(default_factory=list)

    @property
    def remaining(self) -> int:
        return max(self.bought - self.sold, 0)

    def ordered(self, side: Side, session: date) -> bool:
        return any(
            r.side == side and r.status != "skipped" and r.session_date == session
            for r in self.rows
        )

    def skips(self) -> list[PaperPlaybookOrderRecord]:
        return [r for r in self.rows if r.side == "buy" and r.status == "skipped"]

    def buy_attempts(self) -> int:
        return len({r.attempt for r in self.rows if r.side == "buy" and r.status != "skipped"})

    def next_sell_attempt(self) -> int:
        return 1 + max((r.attempt for r in self.rows if r.side == "sell"), default=0)

    def last_sell(self) -> date:
        return max((r.session_date for r in self.rows if r.side == "sell"), default=date.min)


@dataclass
class _Holdings:
    """One account's state, all of it from the same read of its fills."""

    positions: dict[UUID, _Position]
    free: dict[str, int]  # shares held and not in a working sell order, per symbol


@dataclass
class _Run:
    service: PaperService
    user_id: UUID
    account: PaperAccountRecord
    mode: FollowMode
    session: date
    now: datetime
    stats: MirrorStats

    def check_session(self) -> None:
        """Before anything is ordered: a run started just before the open may outlast it."""
        if matcher_open(self.service.clock()):
            raise _SessionOpened


class PlaybookPaperMirror:
    def __init__(
        self,
        repository: QuantRepository,
        settings: Settings,
        clock: Callable[[], datetime] | None = None,
        *,
        rulebooks: Sequence[Rulebook] | None = None,
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.clock = clock
        self.rulebooks = list(rulebooks if rulebooks is not None else packaged_rulebooks())

    @property
    def enabled(self) -> bool:
        s = self.settings
        return s.playbook_paper_enabled and s.paper_trading_enabled and s.playbook_enabled

    # ------------------------------------------------------------------ accounts

    async def ensure_accounts(self, now: datetime | None = None) -> UUID:
        """Create the system user and the accounts of each active rulebook; the user's id."""
        repo = self.repository
        user_id = await repo.ensure_system_user(
            google_sub=SYSTEM_USER_SUB, email=SYSTEM_USER_EMAIL, name=SYSTEM_USER_NAME
        )
        now = now or (self.clock() if self.clock else None)
        assert now is not None
        for rulebook in self.rulebooks:
            if rulebook.status != "active":
                continue
            for mode in MODES:
                await self._ensure_account(user_id, rulebook.id, mode, now)
        return user_id

    async def _ensure_account(
        self, user_id: UUID, rulebook_id: str, mode: FollowMode, now: datetime
    ) -> None:
        repo = self.repository
        key = follow_key(rulebook_id, mode)
        name = f"{SYSTEM_USER_NAME}｜{FOLLOW_LABELS[mode]}"
        # The second name is for an earlier rulebook's account still holding the first.
        for candidate in (name, f"{name}（{rulebook_id}）"[:64]):
            if any(a.follow == key for a in await repo.list_site_paper_accounts()):
                return
            account = PaperAccountRecord(
                user_id=user_id,
                name=candidate,
                initial_cash=self.settings.playbook_paper_initial_cash,
                created_at=now,
                follow=key,
            )
            if await repo.create_paper_account(account, max_accounts=_NO_CAP) == "created":
                return

    # ------------------------------------------------------------------ one run

    async def run(self, now: datetime) -> MirrorStats:
        stats = MirrorStats()
        if not self.enabled or matcher_open(now):
            return stats
        async with self.repository.playbook_mirror_lock() as held:
            if held:
                await self._run(now, stats)
            else:
                logger.info("playbook paper: another run is under way, skipped")
        return stats

    async def _run(self, now: datetime, stats: MirrorStats) -> None:
        clock = self.clock or (lambda: now)
        settings = self.settings
        service = PaperService(
            self.repository,
            slippage_ticks=settings.paper_slippage_ticks,
            max_accounts=settings.paper_max_accounts,
            clock=clock,
            odd_min_commission=settings.paper_odd_lot_min_commission,
        )
        user_id = await self.ensure_accounts(clock())
        session, _ = session_for_order(clock())
        for account in await self.repository.list_site_paper_accounts():
            follow = AccountFollow.parse(account.follow)
            if follow is None:
                continue
            stats.accounts += 1
            run = _Run(service, user_id, account, follow.mode, session, now, stats)
            try:
                await self._run_account(run, follow)
            except asyncio.CancelledError:
                raise
            except _SessionOpened:
                logger.info("playbook paper: the session opened, the rest waits")
                return
            except Exception:
                await self._failed(stats, "account %s", account.id)

    async def _failed(self, stats: MirrorStats, what: str, item: object) -> None:
        stats.errors += 1
        logger.exception("playbook paper: " + what + " failed", item)
        await self.repository.discard_paper_changes()

    async def _run_account(self, run: _Run, follow: AccountFollow) -> None:
        trades: dict[UUID, PlaybookTradeRecord] = {}
        for book in BOOKS[run.mode]:
            found, _ = await self.repository.list_playbook_trades(
                rulebook_id=follow.rulebook_id, book=book
            )
            trades.update({t.id: t for t in found})
        await self._recover(run, trades)
        holdings = await self._holdings(run.account)
        await self._cancel(run, trades, holdings.positions)
        await self._sell(run, trades, holdings)
        await self._buy(run, trades, holdings.positions)

    async def _holdings(self, account: PaperAccountRecord) -> _Holdings:
        repo = self.repository
        rows = await repo.list_paper_playbook_orders(account.id, account.epoch)
        # The matcher may book a fill at any moment. The working orders are read before the
        # fills, so an order it fills in between is seen as working or as filled, never as
        # neither (which would order the trade a second time).
        _, open_orders = await repo.paper_cash_and_working(account.id, account.epoch)
        working = {o.id: o for o in open_orders}
        fills = {
            f.order_id: f for f in await repo.list_paper_fills(account.id, epoch=account.epoch)
        }
        free: dict[str, int] = {}
        for fill in fills.values():
            signed = fill.shares if fill.side == "buy" else -fill.shares
            free[fill.symbol] = free.get(fill.symbol, 0) + signed
        for action in await repo.list_paper_corporate_actions(account.id, epoch=account.epoch):
            free[action.symbol] = free.get(action.symbol, 0) + action.shares_added
        for order in open_orders:
            if order.side == "sell" and order.id not in fills:
                free[order.symbol] = free.get(order.symbol, 0) - order.shares

        positions: dict[UUID, _Position] = {}
        for row in rows:
            position = positions.setdefault(row.trade_id, _Position())
            position.rows.append(row)
            if row.order_id is None:
                continue
            fill = fills.get(row.order_id)
            if fill is not None:
                if row.side == "buy":
                    position.bought += fill.shares
                else:
                    position.sold += fill.shares
                continue
            order = working.get(row.order_id)
            if order is not None:
                (position.buys if row.side == "buy" else position.sells).append(order)
        return _Holdings(positions, free)

    # ------------------------------------------------------------------ recovery

    async def _recover(self, run: _Run, trades: dict[UUID, PlaybookTradeRecord]) -> None:
        """Rows left "placing": the process stopped between reserving and placing."""
        repo, account = self.repository, run.account
        rows = await repo.list_paper_playbook_orders(account.id, account.epoch)
        stuck = [r for r in rows if r.status == "placing" and r.order_id is None]
        if not stuck:
            return
        missing = []
        placed = {(r.trade_id, r.side, r.attempt) for r in rows if r.order_id is not None}
        for row in stuck:
            order = await repo.find_paper_order_by_note(account.id, account.epoch, order_key(row))
            if order is None:
                missing.append(row)
                continue
            await repo.update_paper_playbook_order(
                row.id, status="placed", order_id=order.id, reason=order.reject_reason
            )
            placed.add((row.trade_id, row.side, row.attempt))
            run.stats.recovered += 1
        for row in missing:
            trade = trades.get(row.trade_id)
            try:
                # The other half of a lot + odd pair is already out: complete it rather than
                # leave half a trade, unless its session has gone by.
                if (
                    trade is not None
                    and row.session_date == run.session
                    and (row.trade_id, row.side, row.attempt) in placed
                ):
                    price = await self._prices(run, trade.symbol)
                    if price is not None:
                        run.check_session()
                        await self._submit(run, trade.symbol, row, price)
                        run.stats.recovered += 1
                        continue
                await repo.delete_paper_playbook_orders([row.id])
            except (asyncio.CancelledError, _SessionOpened):
                raise
            except Exception:
                await self._failed(run.stats, "recovering row %s", row.id)

    # ------------------------------------------------------------------ cancel

    async def _cancel(
        self,
        run: _Run,
        trades: dict[UUID, PlaybookTradeRecord],
        positions: dict[UUID, _Position],
    ) -> None:
        for trade_id, position in positions.items():
            trade = trades.get(trade_id)
            if trade is None or not position.buys:
                continue
            unwanted = trade.state in FINISHED_STATES or (
                trade.state == "pending" and trade.signal_date is None
            )
            if not unwanted:
                continue
            for order in list(position.buys):
                # An order whose session has passed already met that day's prices: it is
                # left for reconciliation, not withdrawn after the fact.
                if order.session_date < run.session:
                    continue
                try:
                    run.check_session()
                    await run.service.cancel_order(run.user_id, run.account.id, order.id)
                    position.buys.remove(order)
                    run.stats.cancelled += 1
                except PaperConflict:
                    pass  # filled or expired meanwhile: the next run sees which
                except (asyncio.CancelledError, _SessionOpened):
                    raise
                except Exception:
                    await self._failed(run.stats, "cancelling order %s", order.id)

    # ------------------------------------------------------------------ sell

    async def _sell(
        self,
        run: _Run,
        trades: dict[UUID, PlaybookTradeRecord],
        holdings: _Holdings,
    ) -> None:
        positions, free = holdings.positions, holdings.free
        # Shares held beyond what the trades bought are stock dividends; they leave with the
        # first full exit of the symbol.
        spare = dict(free)
        for trade_id, position in positions.items():
            if trade_id in trades:
                symbol = trades[trade_id].symbol
                offered = sum(order.shares for order in position.sells)
                spare[symbol] = spare.get(symbol, 0) - max(position.remaining - offered, 0)

        for trade_id, position in sorted(positions.items(), key=lambda item: str(item[0])):
            trade = trades.get(trade_id)
            if (
                trade is None
                or position.remaining <= 0
                or position.sells
                or position.ordered("sell", run.session)
            ):
                continue
            try:
                symbol = trade.symbol
                wanted = _exit_shares(trade, position)
                extra = max(spare[symbol], 0) if wanted is None else 0  # None: everything
                shares = (position.remaining if wanted is None else wanted) + extra
                shares = min(shares, free.get(symbol, 0))
                if await self._sell_one(run, trade, position, shares):
                    free[symbol] -= shares
                    spare[symbol] -= extra
            except (asyncio.CancelledError, _SessionOpened):
                raise
            except Exception:
                await self._failed(run.stats, "selling trade %s", trade_id)

        # A stock dividend booked after the exit was ordered is left over once it has filled:
        # nothing else would ever sell it, so it goes as one more exit of the last trade sold.
        holders: dict[str, list[UUID]] = {}
        for trade_id in positions:
            if trade_id in trades:
                holders.setdefault(trades[trade_id].symbol, []).append(trade_id)
        for symbol, trade_ids in sorted(holders.items()):
            own = [positions[trade_id] for trade_id in trade_ids]
            if spare[symbol] <= 0 or any(
                p.remaining or p.sells or p.ordered("sell", run.session) for p in own
            ):
                continue
            last = max(trade_ids, key=lambda i: (positions[i].last_sell(), str(i)))
            try:
                await self._sell_one(run, trades[last], positions[last], spare[symbol])
            except (asyncio.CancelledError, _SessionOpened):
                raise
            except Exception:
                await self._failed(run.stats, "selling the dividend shares of trade %s", last)

    async def _sell_one(
        self, run: _Run, trade: PlaybookTradeRecord, position: _Position, shares: int
    ) -> bool:
        if shares <= 0:
            return False
        prices = await self._prices(run, trade.symbol)
        if prices is None:
            run.stats.skip("no_price")
            return False
        return await self._place(run, trade, "sell", position.next_sell_attempt(), shares, prices)

    # ------------------------------------------------------------------ buy

    async def _buy(
        self,
        run: _Run,
        trades: dict[UUID, PlaybookTradeRecord],
        positions: dict[UUID, _Position],
    ) -> None:
        opened = local_date(run.account.created_at)
        finished = latest_finished_session(run.now)
        # The record may lack the last session while its data is still being published, but no
        # more: after an outage it could be waiting for an entry that is long past.
        oldest = previous_trading_day(finished)
        candidates = []
        for trade in trades.values():
            if trade.signal_date is None:
                continue
            position = positions.get(trade.id) or _Position()
            if (
                position.bought
                or position.buys
                or position.ordered("buy", run.session)
                or position.buy_attempts() >= MAX_BUY_ATTEMPTS
                or any(r.reason in FINAL_SKIPS for r in position.skips())
            ):
                continue
            # A signal the record is still waiting to enter is bought whenever it was given: the
            # record enters at the next close too, so an account opened on a holiday still gets
            # the list published before it. Only an entry the record has already made is tied to
            # the account's first day: it must not buy into positions older than itself.
            entered_today = (
                trade.state == "open"
                and trade.entry_date == finished
                and trade.entry_date >= opened
                and not _exit_ordered(trade)
            )
            waiting = trade.state == "pending" and _seen_through(trade) >= oldest
            if waiting or entered_today:
                candidates.append(trade)
        if not candidates:
            return
        candidates.sort(
            key=lambda t: (t.signal_date, t.setup, t.evidence.get("rank", _NO_CAP), t.symbol)
        )
        summary = await run.service.get_account(run.user_id, run.account.id)
        budget = D(summary.equity) * D(str(self.settings.playbook_paper_slot_pct)) / 100
        # (setup, symbol) -> the trades that already stand for it
        standing: dict[tuple[str, str], set[UUID]] = {}
        for trade_id, position in positions.items():
            if trade_id in trades and (position.remaining or position.buys):
                key = (trades[trade_id].setup, trades[trade_id].symbol)
                standing.setdefault(key, set()).add(trade_id)

        for trade in candidates:
            try:
                position = positions.get(trade.id) or _Position()
                key = (trade.setup, trade.symbol)
                if run.mode == "ignore_gate" and standing.get(key, set()) - {trade.id}:
                    await self._skip(run, trade, position, "duplicate")
                    continue
                if await self._buy_one(run, trade, position, budget):
                    standing.setdefault(key, set()).add(trade.id)
            except (asyncio.CancelledError, _SessionOpened):
                raise
            except Exception:
                await self._failed(run.stats, "buying trade %s", trade.id)

    async def _buy_one(
        self, run: _Run, trade: PlaybookTradeRecord, position: _Position, budget: Decimal
    ) -> bool:
        prices = await self._prices(run, trade.symbol)
        if prices is None:
            await self._skip(run, trade, position, "no_price")
            return False
        shares = int((budget / prices.reference).to_integral_value(ROUND_FLOOR))
        if shares <= 0:
            await self._skip(run, trade, position, "price_above_slot")
            return False
        # The whole trade must fit: place_order reserves each part at its cap price.
        needed, available = 0, 0
        for unit, size in _split(shares):
            request = _request(trade.symbol, "buy", unit, size, prices)
            checked = await run.service.evaluate(run.account, request, now=run.service.clock())
            needed += checked.reserve
            available = checked.available_cash
        if needed > available:
            await self._skip(run, trade, position, "no_cash")
            return False
        # An earlier "not this time" no longer describes the trade.
        await self.repository.delete_paper_playbook_orders([r.id for r in position.skips()])
        return await self._place(run, trade, "buy", position.buy_attempts() + 1, shares, prices)

    async def _skip(
        self, run: _Run, trade: PlaybookTradeRecord, position: _Position, reason: str
    ) -> None:
        run.stats.skip(reason)
        old = position.skips()
        if [(r.reason, r.session_date) for r in old] == [(reason, run.session)]:
            return
        await self.repository.delete_paper_playbook_orders([r.id for r in old])
        await self.repository.add_paper_playbook_orders(
            [
                PaperPlaybookOrderRecord(
                    account_id=run.account.id,
                    epoch=run.account.epoch,
                    trade_id=trade.id,
                    side="buy",
                    attempt=position.buy_attempts() + 1,
                    unit="lot",
                    shares=0,
                    session_date=run.session,
                    status="skipped",
                    reason=reason,
                    created_at=run.service.clock(),
                )
            ]
        )

    # ------------------------------------------------------------------ placing

    async def _place(
        self,
        run: _Run,
        trade: PlaybookTradeRecord,
        side: Side,
        attempt: int,
        shares: int,
        prices: _Prices,
    ) -> bool:
        """Reserve the rows of both parts at once, then place each order."""
        run.check_session()
        rows = [
            PaperPlaybookOrderRecord(
                account_id=run.account.id,
                epoch=run.account.epoch,
                trade_id=trade.id,
                side=side,
                attempt=attempt,
                unit=unit,
                shares=size,
                session_date=run.session,
                status="placing",
                created_at=run.service.clock(),
            )
            for unit, size in _split(shares)
        ]
        if not await self.repository.add_paper_playbook_orders(rows):
            return False  # another run has this attempt
        for row in rows:
            await self._submit(run, trade.symbol, row, prices)
        return True

    async def _submit(
        self, run: _Run, symbol: str, row: PaperPlaybookOrderRecord, prices: _Prices
    ) -> None:
        request = _request(symbol, row.side, row.unit, row.shares, prices, note=order_key(row))
        order = await run.service.place_order(
            run.user_id, run.account.id, request, source="playbook"
        )
        if not await self.repository.update_paper_playbook_order(
            row.id, status="placed", order_id=order.id, reason=order.reject_reason
        ):
            # Only possible if the run lock was lost on the way. The next run reserves the
            # attempt again, is refused a second order of this key and then finds this one.
            logger.error("playbook paper: the row of order %s is gone", order.id)
        if order.status == "rejected":
            logger.warning(
                "playbook paper: %s %s rejected: %s", row.side, symbol, order.reject_reason
            )
        elif row.side == "buy":
            run.stats.buys_placed += 1
        else:
            run.stats.sells_placed += 1

    async def _prices(self, run: _Run, symbol: str) -> _Prices | None:
        """The reference ``place_order`` validates against, and the odd-lot limit prices."""
        view = (await load_market(self.repository, [symbol])).get(symbol)
        if view is None or not view.known:
            return None
        quote = view.quote
        reference = resolve_reference(
            run.session,
            quote_reference=D(str(quote.reference)) if quote and quote.reference else None,
            quote_price=D(str(quote.price)) if quote else None,
            quote_date=view.quote_date,
            official_close=view.official_close,
            official_date=view.official_date,
        )
        if price_limit_pct_for(symbol) is not None:
            if reference is None:
                return None
            down, up = limits_for_symbol(reference, symbol)
            assert down is not None and up is not None
            return _Prices(reference, buy_limit=up, sell_limit=down)
        # No daily limit: the band place_order reserves a market buy at, mirrored for sells.
        info = price_info(view, run.now)
        if info is None:
            return None
        etf = symbol_is_etf(symbol)
        return _Prices(
            info.price,
            buy_limit=round_to_tick_down(info.price * NO_LIMIT_RESERVE_FACTOR, etf=etf),
            sell_limit=round_to_tick_up(info.price * (2 - NO_LIMIT_RESERVE_FACTOR), etf=etf),
        )


@dataclass(frozen=True)
class _Prices:
    reference: Decimal
    buy_limit: Decimal
    sell_limit: Decimal


def _split(shares: int) -> list[tuple[OrderUnit, int]]:
    """Board lots first, then the odd remainder; a part of zero shares is left out."""
    odd = shares % BOARD_LOT
    parts: list[tuple[OrderUnit, int]] = [("lot", shares - odd), ("odd", odd)]
    return [(unit, size) for unit, size in parts if size]


def _request(
    symbol: str,
    side: Side,
    unit: OrderUnit,
    shares: int,
    prices: _Prices,
    *,
    note: str | None = None,
) -> OrderRequest:
    """Board lots go at market; odd lots must be limit orders, priced at the day's limit."""
    if unit == "lot":
        return OrderRequest(
            symbol=symbol, side=side, order_type="market", lots=shares // BOARD_LOT, note=note
        )
    return OrderRequest(
        symbol=symbol,
        side=side,
        order_type="limit",
        limit_price=prices.buy_limit if side == "buy" else prices.sell_limit,
        unit="odd",
        shares=shares,
        note=note,
    )


def _seen_through(trade: PlaybookTradeRecord) -> date:
    """The last session the record has carried the trade over."""
    last = trade.progress.get("last_day")
    if last is not None:
        return date.fromisoformat(last)
    return trade.signal_date or trade.review_date


def _exit_ordered(trade: PlaybookTradeRecord) -> bool:
    order = trade.progress.get("order")
    return order is not None and order["fraction"] >= _EVERYTHING


def _exit_shares(trade: PlaybookTradeRecord, position: _Position) -> int | None:
    """Shares to sell now: None for everything, 0 for nothing.

    Partial exits are counted cumulatively (sold by the record plus ordered), so an order the
    record has not executed yet is not sold a second time.
    """
    if trade.state in FINISHED_STATES:
        return None
    order = trade.progress.get("order")
    share = sum(sale["fraction"] for sale in trade.progress.get("sales", []))
    if order is not None:
        share += order["fraction"]
    if _exit_ordered(trade) or share >= _EVERYTHING:
        return None
    if share <= 0:
        return 0
    target = max(floor(position.bought * share + 1e-9), 1)
    return max(min(target - position.sold, position.remaining), 0)
