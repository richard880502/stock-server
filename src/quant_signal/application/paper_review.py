"""Daily holdings review (每日持股檢視) for a paper account.

Reads stored data only (fills, AI proposals, official daily rows, daily bars, dividend
events, risk flags) and runs the pure rules of ``quant/paper_review``. No LLM, no order, no
vendor call, no write. ``as_of`` works like the other point-in-time reads: the book is the
fills and corporate actions up to that session, prices are that session's official closes,
and an event or flag counts only when it had been published by the end of that date.

Without ``as_of`` (or with a date that is not before today) the review is "the latest": the
book as it is now, the newest stored official close, and dividend dates counted from today
(Taipei), so on an ex-date morning, before that day's rows exist, the event reads "today".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from quant_signal.application.data_sync import TpexDataSyncService, TwseDataSyncService
from quant_signal.application.paper_actions import load_book
from quant_signal.application.paper_market import account_start_date, readable
from quant_signal.application.paper_trading import PaperInvalid, PaperNotFound
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.models import Bar, SignalSnapshot
from quant_signal.domain.paper import PaperAccountRecord, PaperFillRecord
from quant_signal.domain.paper_actions import CorporateActionRecord
from quant_signal.domain.paper_review import (
    HoldingsReview,
    ReviewAlert,
    ReviewPosition,
    ReviewSignal,
    ReviewSummary,
    ReviewThresholds,
)
from quant_signal.domain.tw_trading import BOARD_LOT
from quant_signal.quant import paper_review as rules
from quant_signal.quant.engine import QuantSignalEngine
from quant_signal.quant.paper_calendar import (
    TAIPEI,
    is_trading_day,
    local,
    local_date,
    next_trading_day,
    previous_trading_day,
)
from quant_signal.quant.paper_matching import to_money
from quant_signal.quant.paper_review import Alert, Thresholds

D = Decimal
# Calendar days of daily bars read for one signal. The engine looks at the last 61 closes
# (plus 25 for the trend line), about 90 calendar days; 200 leaves a wide margin and is far
# less than a symbol's full history.
BAR_LOOKBACK_DAYS = 200
# "Signal when bought" reuses the bars read for today when the day before the buy is this
# close to today (its 200-day window then still holds the 90 days it needs).
BAR_REUSE_DAYS = 60
CONFERENCE_NOTE = "法人說明會沒有公開的結構化資料來源，本系統未收錄，所以不會提醒。"

HoldingCycle = tuple[date, set[UUID]]  # (opened on, ids of the buy orders since)


def _cutoff(day: date) -> datetime:
    """Everything published through the end of ``day`` (Taipei time)."""
    return datetime.combine(day, time.max, TAIPEI)


def _pct(numerator: int, denominator: int) -> float:
    return round(numerator / denominator * 100, 2) if denominator else 0.0


def benchmark_for(symbol: str) -> str:
    """The index the stock page compares ``symbol`` with: the sync service's own index
    symbol for its market (^TWII for listed, ^TWOII for OTC)."""
    service = TpexDataSyncService if symbol.upper().endswith(".TWO") else TwseDataSyncService
    return service.index_symbol


def by_date(rows: Iterable[Any]) -> dict[date, Any]:
    """One row per trading date. Several sources can hold the same date; the choice is the
    one ``paper_market._official_rows`` makes (rows sorted by date then source, the last
    wins), so closes here agree with the rest of paper trading."""
    return {r.trading_date: r for r in sorted(rows, key=lambda r: (r.trading_date, r.source))}


def opened_holdings(
    fills: list[PaperFillRecord],
    actions: list[CorporateActionRecord] = (),  # type: ignore[assignment]
    *,
    through: date,
) -> dict[str, HoldingCycle]:
    """Per currently held symbol: the date its present holding was opened (shares went from
    zero to positive) and the ids of the buy orders that filled since.

    Fills and company actions are walked together in the book's own order (time, an action
    before a fill at the same instant, then id), and a stock dividend adds shares, so a
    holding that only a bonus keeps open is still open here, as in the book.
    """
    events: list[tuple[datetime, int, str, Any]] = [
        (f.filled_at, 1, str(f.id), f) for f in fills if local_date(f.filled_at) <= through
    ] + [(a.ex_at, 0, str(a.id), a) for a in actions if a.ex_date <= through]
    events.sort(key=lambda e: e[:3])
    held: dict[str, int] = {}
    state: dict[str, HoldingCycle] = {}
    for when, order, _, item in events:
        shares = held.get(item.symbol, 0)
        if order == 0:  # a company action
            held[item.symbol] = shares + item.shares_added
        elif item.side == "buy":
            if shares <= 0:
                state[item.symbol] = (local_date(when), set())
            state[item.symbol][1].add(item.order_id)
            held[item.symbol] = shares + item.shares
        else:
            held[item.symbol] = shares - min(item.shares, shares)
            if held[item.symbol] == 0:
                state.pop(item.symbol, None)
    return {s: v for s, v in state.items() if held.get(s, 0) > 0}


def summarize(positions: list[ReviewPosition]) -> ReviewSummary:
    counts = {"action": 0, "watch": 0, "info": 0, "quiet": 0}
    for position in positions:
        counts[position.severity or "quiet"] += 1
    if not positions:
        text = "目前沒有持股。"
    else:
        text = f"共 {len(positions)} 檔持股："
        if counts["action"] or counts["watch"]:
            parts = []
            if counts["action"]:
                parts.append(f"{counts['action']} 檔有項目已觸及")
            if counts["watch"]:
                parts.append(f"{counts['watch']} 檔有項目接近或變化")
            text += "、".join(parts) + "。"
        else:
            text += "沒有已觸及、接近或變化的項目。"
    return ReviewSummary(positions=len(positions), text=text, **counts)


class PaperReviewService:
    def __init__(
        self,
        repo: Any,
        *,
        clock: Callable[[], datetime] | None = None,
        thresholds: Thresholds = rules.DEFAULT_THRESHOLDS,
        site_accounts: bool = False,
    ) -> None:
        self.repo = repo
        self.site_accounts = site_accounts
        self.clock = clock or (lambda: datetime.now(UTC))
        self.th = thresholds
        self.engine = QuantSignalEngine()

    async def review(
        self, user_id: UUID, account_id: UUID, as_of: date | None = None
    ) -> HoldingsReview:
        account = await self.repo.get_paper_account(account_id)
        if not readable(account, user_id, site_accounts=self.site_accounts):
            raise PaperNotFound("找不到這個模擬帳戶")
        assert account is not None
        now = self.clock()
        today = local(now).date()
        if as_of is not None and as_of >= today:
            as_of = None  # today or later: the latest review
        start = account_start_date(account)
        if as_of is not None and as_of < start:
            raise PaperInvalid(
                f"這個日期早於帳戶目前這一期的開始日（{start.isoformat()}），"
                "這一期之前沒有持股紀錄，無法檢視"
            )
        sessions = await self.repo.list_market_trading_dates(
            None, as_of=as_of, limit=self.th.flow_long_sessions
        )
        if not sessions:
            return self._empty(account, as_of, None, today, ["還沒有任何行情資料，無法檢視持股。"])
        day = sessions[0]  # newest first
        cutoff = _cutoff(as_of) if as_of is not None else now

        # Latest review: the book as it is right now (a buy made today, before today's
        # official row exists, is included). Past review: the book at the end of ``day``.
        through = None if as_of is None else day
        book = await load_book(self.repo, account.id, account.epoch, through=through)
        states = book.open_positions()
        ledger = await self.repo.list_paper_ledger(account.id, account.epoch)
        cash = sum(e.amount for e in ledger if through is None or local_date(e.at) <= through)
        if not states:
            return self._empty(account, as_of, day, today, [CONFERENCE_NOTE], cash=cash)

        symbols = [s.symbol for s in states]
        fills = await self.repo.list_paper_fills(account.id, epoch=account.epoch)
        actions = await self.repo.list_paper_corporate_actions(account.id, epoch=account.epoch)
        opened = opened_holdings(fills, actions, through=through or date.max)
        calendar = await self._calendar(sessions, day, opened)
        rows = await self._official_rows(symbols, sessions, calendar, opened, day)
        closes = {s: self._latest_close(rows.get(s, {}), day) for s in symbols}

        notes = [CONFERENCE_NOTE]
        values: dict[str, int] = {}
        for state in states:
            close = closes[state.symbol]
            price = close[0] if close else state.avg_cost.quantize(D("0.01"))
            values[state.symbol] = to_money(D(state.shares) * price)
        equity = cash + sum(values.values())

        levels = await self._levels(opened)
        anchor = today if as_of is None else day
        dividends = await self._dividends(symbols, anchor, as_of is None, cutoff)
        flags = await self._flags(symbols, cutoff)
        signals = await self._signals(
            symbols, day, {s: opened[s][0] for s in symbols if s in opened}
        )

        positions: list[ReviewPosition] = []
        unpriced: list[str] = []
        no_signal: list[str] = []
        for state in states:
            symbol = state.symbol
            close_info = closes[symbol]
            if close_info is None:
                unpriced.append(symbol)
            close, close_date, name = close_info or (None, None, symbol)
            value = values[symbol]
            pnl = value - state.cost
            weight = _pct(value, equity) if equity > 0 else 0.0
            opened_on = opened[symbol][0] if symbol in opened else None
            stop, target = levels.get(symbol, (None, None))
            alerts: list[Alert | None] = []

            if close is not None:
                if stop is not None:
                    alerts.append(rules.stop_alert(close, stop, self.th))
                if target is not None:
                    alerts.append(rules.target_alert(close, target, self.th))
            if stop is None:
                alerts.append(rules.no_stop_alert())

            signal = signals.get(symbol)
            if signal is None:
                no_signal.append(symbol)
            else:
                alerts.append(
                    rules.signal_alert(
                        signal.action, signal.score, signal.open_action, signal.open_score
                    )
                )

            if not is_etf_symbol(symbol):
                alerts.append(self._flow(rows.get(symbol, {}), sessions, calendar, opened_on))
            for ex_kind, ex_date, away, cash_ps, stock_ps in dividends.get(symbol, []):
                alerts.append(
                    rules.ex_date_alert(
                        kind=ex_kind,
                        ex_date=ex_date,
                        sessions_away=away,
                        shares=state.shares,
                        cash_per_share=cash_ps,
                        stock_per_share=stock_ps,
                        th=self.th,
                    )
                )
            if symbol in flags:
                flag = flags[symbol]
                alerts.append(rules.risk_flag_alert(flag.kind, flag.end_date, flag.reason))
            alerts.append(rules.concentration_alert(weight, self.th))

            kept = rules.sort_alerts([a for a in alerts if a is not None])
            link = f"/stock/{symbol}"
            positions.append(
                ReviewPosition(
                    symbol=symbol,
                    name=name,
                    shares=state.shares,
                    lots=state.shares // BOARD_LOT,
                    odd_shares=state.shares % BOARD_LOT,
                    avg_cost=round(float(state.avg_cost), 2),
                    close=None if close is None else float(close),
                    close_date=close_date,
                    market_value=value,
                    unrealized_pnl=pnl,
                    unrealized_pct=_pct(pnl, state.cost) if state.cost else None,
                    weight_pct=weight,
                    opened_on=opened_on,
                    stop_loss=None if stop is None else float(stop),
                    take_profit=None if target is None else float(target),
                    stop_distance_pct=(
                        None if stop is None or close is None else rules.distance_pct(close, stop)
                    ),
                    target_distance_pct=(
                        None
                        if target is None or close is None
                        else rules.distance_pct(close, target)
                    ),
                    signal=signal,
                    severity=rules.worst_severity(kept),
                    alerts=[
                        ReviewAlert(kind=a.kind, severity=a.severity, message=a.message, link=link)  # type: ignore[arg-type]
                        for a in kept
                    ],
                    link=link,
                )
            )
        positions.sort(
            key=lambda p: (
                rules.SEVERITY_RANK.get(p.severity or "", 3),
                -sum(1 for a in p.alerts if a.severity != "info"),
                -p.weight_pct,
                p.symbol,
            )
        )
        if unpriced:
            notes.append(
                f"{'、'.join(unpriced)} 查無收盤價，市值暫以成本價計算，不做停損與目標價比對。"
            )
        if no_signal:
            notes.append(
                f"{'、'.join(no_signal)} 還沒有足夠的日線歷史（尚未追蹤），所以沒有技術訊號。"
            )
        return HoldingsReview(
            account_id=str(account.id),
            as_of=day,
            requested_as_of=as_of,
            equity=equity,
            cash=cash,
            summary=summarize(positions),
            positions=positions,
            thresholds=ReviewThresholds(**self.th.__dict__),
            notes=notes,
        )

    def _empty(
        self,
        account: PaperAccountRecord,
        as_of: date | None,
        day: date | None,
        today: date,
        notes: list[str],
        *,
        cash: int = 0,
    ) -> HoldingsReview:
        return HoldingsReview(
            account_id=str(account.id),
            as_of=day or as_of or today,
            requested_as_of=as_of,
            equity=cash,
            cash=cash,
            summary=summarize([]),
            positions=[],
            thresholds=ReviewThresholds(**self.th.__dict__),
            notes=notes,
        )

    # --- storage reads -----------------------------------------------------------------

    async def _calendar(
        self, sessions: list[date], day: date, opened: dict[str, HoldingCycle]
    ) -> list[date]:
        """Trading dates, newest first, back far enough to find the sessions before the
        oldest open date (one query; the 20 newest are already ``sessions``)."""
        if not opened:
            return sessions
        oldest = min(cycle[0] for cycle in opened.values())
        if len([d for d in sessions if d < oldest]) >= self.th.flow_short_sessions:
            return sessions
        # At most one session per calendar day, so this many rows reach back past ``oldest``.
        needed = (day - oldest).days + 2 * self.th.flow_short_sessions + 7
        return await self.repo.list_market_trading_dates(None, as_of=day, limit=needed)

    async def _official_rows(
        self,
        symbols: list[str],
        sessions: list[date],
        calendar: list[date],
        opened: dict[str, HoldingCycle],
        day: date,
    ) -> dict[str, dict[date, Any]]:
        """One query for every holding's daily rows: the newest sessions (closes, recent
        flows, volume) and the sessions before each buy (flows at the buy). One row per
        (symbol, date), chosen as ``by_date`` does."""
        wanted = set(sessions)
        for cycle in opened.values():
            wanted.update(self._before(calendar, cycle[0]))
        stocks = [s for s in symbols if not is_etf_symbol(s)]
        etfs = [s for s in symbols if is_etf_symbol(s)]
        found: list[Any] = []
        if stocks:
            found += await self.repo.list_market_stock_rows(stocks, sorted(wanted))
        if etfs:
            found += await self.repo.list_etf_rows(
                etfs, as_of=day, sessions=self.th.flow_long_sessions
            )
        grouped: dict[str, list[Any]] = {}
        for row in found:
            grouped.setdefault(row.symbol, []).append(row)
        return {symbol: by_date(items) for symbol, items in grouped.items()}

    def _before(self, calendar: list[date], opened_on: date) -> list[date]:
        """The ``flow_short`` sessions ending the session BEFORE ``opened_on``, newest first."""
        return [d for d in calendar if d < opened_on][: self.th.flow_short_sessions]

    @staticmethod
    def _latest_close(rows: dict[date, Any], day: date) -> tuple[Decimal, date, str] | None:
        """(close, its date, name) of the newest row on or before ``day``."""
        dates = [d for d in rows if d <= day]
        if not dates:
            return None
        row = rows[max(dates)]
        return D(str(row.close)).quantize(D("0.01")), row.trading_date, row.name or row.symbol

    async def _levels(
        self, opened: dict[str, HoldingCycle]
    ) -> dict[str, tuple[Decimal | None, Decimal | None]]:
        """Stop-loss and target of the newest accepted AI proposal behind each holding.

        A holding links to a proposal through the buy orders that filled since it was
        opened (the proposal's ``order_id`` is one of them), looked up by those order ids.
        Manual buys carry no levels.
        """
        order_ids = [oid for _, ids in opened.values() for oid in ids]
        proposals = await self.repo.list_paper_proposals_for_orders(order_ids)
        found: dict[str, tuple[Decimal | None, Decimal | None]] = {}
        for proposal in sorted(proposals, key=lambda p: (p.decided_at or p.created_at, str(p.id))):
            holding = opened.get(proposal.symbol)
            if (
                holding is None
                or proposal.status != "accepted"
                or proposal.order_id not in holding[1]
            ):
                continue
            found[proposal.symbol] = (
                _level(proposal.payload.get("stop_loss")),
                _level(proposal.payload.get("take_profit")),
            )
        return found

    async def _signals(
        self, symbols: list[str], day: date, opened_on: dict[str, date]
    ) -> dict[str, ReviewSignal]:
        """Each symbol's signal at ``day`` and as it could be seen when the holding was
        bought (as of the session BEFORE the buy day, whose own data is published after the
        close), with the same benchmark the stock page uses. Bars are read from a bounded
        start; the signal at the buy is computed once per holding."""
        benchmark_bars: dict[str, tuple[date, list[Bar]]] = {}  # index -> (read from, bars)

        async def benchmark(symbol: str, since: date) -> list[Bar]:
            name = benchmark_for(symbol)
            known = benchmark_bars.get(name)
            if known is None or known[0] > since:
                known = benchmark_bars[name] = (
                    since,
                    await self.repo.list_bars(name, start=since, end=day),
                )
            return known[1]

        start_now = day - timedelta(days=BAR_LOOKBACK_DAYS)
        out: dict[str, ReviewSignal] = {}
        for symbol in symbols:
            before = None
            if symbol in opened_on:
                before = previous_trading_day(opened_on[symbol])
            start_before = None if before is None else before - timedelta(days=BAR_LOOKBACK_DAYS)
            own_now = await self.repo.list_bars(symbol, start=start_now, end=day)
            own_before = own_now
            if before is not None and (day - before).days > BAR_REUSE_DAYS:
                own_before = await self.repo.list_bars(symbol, start=start_before, end=before)
            # One benchmark read per index, wide enough for both dates.
            since = min(start_now, start_before) if start_before else start_now
            bench = await benchmark(symbol, since)
            now = self._snapshot(own_now, bench, day)
            if now is None:
                continue
            then = None if before is None else self._snapshot(own_before, bench, before)
            out[symbol] = ReviewSignal(
                action=now.action.value,
                score=round(now.score, 1),
                open_action=None if then is None else then.action.value,
                open_score=None if then is None else round(then.score, 1),
            )
        return out

    def _snapshot(self, bars: list[Bar], bench: list[Bar], day: date) -> SignalSnapshot | None:
        try:
            return self.engine.analyze(bars, as_of=day, benchmark_bars=bench or None)
        except ValueError:  # fewer bars than the engine needs, or none stored
            return None

    def _flow(
        self,
        rows: dict[date, Any],
        sessions: list[date],
        calendar: list[date],
        opened_on: date | None,
    ) -> Alert | None:
        """Institutional net buying/selling (shares, total of the three) before the buy and now."""
        short, long = self.th.flow_short_sessions, self.th.flow_long_sessions
        if opened_on is None or len(sessions) < long or not rows:
            return None
        before = self._before(calendar, opened_on)
        if len(before) < short:
            return None
        volume = sum(rows[d].volume for d in sessions if d in rows)
        return rules.flow_alert(
            _net([rows[d].total_net if d in rows else None for d in before], short),
            _net([rows[d].total_net if d in rows else None for d in sessions[:short]], short),
            _net([rows[d].total_net if d in rows else None for d in sessions[:long]], long),
            volume,
            self.th,
        )

    async def _dividends(
        self, symbols: list[str], anchor: date, include_anchor: bool, cutoff: datetime
    ) -> dict[str, list[tuple[str, date, int, float | None, float | None]]]:
        """Ex-dates inside the look-ahead window: (kind, date, sessions away, cash per
        share, stock per share) per symbol, every event of the day (cash and stock).

        ``anchor`` is today for the latest review (an ex-date today counts, as 0 sessions
        away, because the day's rows may not exist yet) and the reviewed session for a past
        one (that session's own ex-dates are already over).
        """
        ahead: list[date] = []
        current = anchor
        for _ in range(self.th.ex_date_sessions):
            current = next_trading_day(current)
            ahead.append(current)
        first = anchor if include_anchor and is_trading_day(anchor) else ahead[0]
        events = await self.repo.list_dividend_events(symbols, first, ahead[-1], cutoff)
        found: dict[str, list] = {}
        seen: set[tuple[str, date, str]] = set()
        for event in events:
            key = (event.symbol, event.ex_date, event.kind)
            if key in seen:
                continue
            if event.ex_date == anchor and include_anchor:
                away = 0
            elif event.ex_date in ahead:
                away = ahead.index(event.ex_date) + 1
            else:
                continue
            seen.add(key)
            found.setdefault(event.symbol, []).append(
                (
                    event.kind,
                    event.ex_date,
                    away,
                    event.cash_dividend_per_share,
                    event.stock_dividend_per_share,
                )
            )
        return found

    async def _flags(self, symbols: list[str], cutoff: datetime) -> dict[str, Any]:
        """One flag per symbol: a disposition outranks an attention."""
        chosen: dict[str, Any] = {}
        for flag in await self.repo.active_risk_flags(cutoff, symbols):
            current = chosen.get(flag.symbol)
            if current is None or (flag.kind == "disposition" and current.kind != "disposition"):
                chosen[flag.symbol] = flag
        return chosen


def _level(value: Any) -> Decimal | None:
    if value is None:
        return None
    level = D(str(value))
    return level if level > 0 else None


def _net(values: list[int | None], need: int) -> int | None:
    """Sum of ``need`` figures, or None when any is missing."""
    if len(values) < need or any(v is None for v in values):
        return None
    return sum(v for v in values if v is not None)
