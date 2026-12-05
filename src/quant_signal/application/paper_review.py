"""Daily holdings review (每日持股檢視) for a paper account.

Reads stored data only (fills, AI proposals, official daily rows, daily bars, dividend
events, risk flags) and runs the pure rules of ``quant/paper_review``. No LLM, no order, no
vendor call, no write. ``as_of`` works like the other point-in-time reads: the book is the
fills and corporate actions up to that session, prices are that session's official closes,
and an event or flag counts only when it had been published by the end of that date.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from quant_signal.application.paper_actions import load_book
from quant_signal.application.paper_market import owned
from quant_signal.application.paper_trading import PaperNotFound
from quant_signal.application.services import SignalService
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.models import SignalSnapshot
from quant_signal.domain.paper import PaperAccountRecord, PaperFillRecord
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
from quant_signal.quant.paper_calendar import TAIPEI, local_date, next_trading_day
from quant_signal.quant.paper_matching import to_money
from quant_signal.quant.paper_review import Alert, Thresholds

D = Decimal
PROPOSAL_PAGE = 200
CONFERENCE_NOTE = "法人說明會沒有公開的結構化資料來源，本系統未收錄，所以不會提醒。"


def _cutoff(day: date) -> datetime:
    """Everything published through the end of ``day`` (Taipei time)."""
    return datetime.combine(day, time.max, TAIPEI)


def _pct(numerator: int, denominator: int) -> float:
    return round(numerator / denominator * 100, 2) if denominator else 0.0


def opened_holdings(
    fills: list[PaperFillRecord], *, through: date
) -> dict[str, tuple[date, set[UUID]]]:
    """Per currently held symbol: the date its present holding was opened (shares went from
    zero to positive) and the ids of the buy orders that filled since.

    Only fills are walked: a stock dividend never opens a holding from zero.
    """
    held: dict[str, int] = {}
    state: dict[str, tuple[date, set[UUID]]] = {}
    for fill in sorted(fills, key=lambda f: (f.filled_at, str(f.id))):
        day = local_date(fill.filled_at)
        if day > through:
            break
        shares = held.get(fill.symbol, 0)
        if fill.side == "buy":
            if shares <= 0:
                state[fill.symbol] = (day, set())
            state[fill.symbol][1].add(fill.order_id)
            held[fill.symbol] = shares + fill.shares
        else:
            held[fill.symbol] = max(0, shares - fill.shares)
            if held[fill.symbol] == 0:
                state.pop(fill.symbol, None)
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
                parts.append(f"{counts['action']} 檔需要處理")
            if counts["watch"]:
                parts.append(f"{counts['watch']} 檔要留意")
            text += "、".join(parts) + "。"
        else:
            text += "今天沒有需要處理或特別留意的事項。"
    return ReviewSummary(positions=len(positions), text=text, **counts)


class PaperReviewService:
    def __init__(
        self,
        repo: Any,
        *,
        clock: Callable[[], datetime] | None = None,
        thresholds: Thresholds = rules.DEFAULT_THRESHOLDS,
    ) -> None:
        self.repo = repo
        self.clock = clock or (lambda: datetime.now(UTC))
        self.th = thresholds

    async def review(
        self, user_id: UUID, account_id: UUID, as_of: date | None = None
    ) -> HoldingsReview:
        account = await self.repo.get_paper_account(account_id)
        if not owned(account, user_id):
            raise PaperNotFound("找不到這個模擬帳戶")
        assert account is not None
        sessions = await self.repo.list_market_trading_dates(
            None, as_of=as_of, limit=self.th.flow_long_sessions
        )
        if not sessions:
            return self._empty(account, as_of, None, ["還沒有任何行情資料，無法檢視持股。"])
        day = sessions[0]  # newest first
        cutoff = _cutoff(as_of) if as_of is not None else self.clock()

        # Latest review: the book as it is right now (a buy made today, before today's
        # official row exists, is included). Past review: the book at the end of ``day``.
        through = None if as_of is None else day
        book = await load_book(self.repo, account.id, account.epoch, through=through)
        states = book.open_positions()
        ledger = await self.repo.list_paper_ledger(account.id, account.epoch)
        cash = sum(e.amount for e in ledger if through is None or local_date(e.at) <= through)
        if not states:
            return self._empty(account, as_of, day, [CONFERENCE_NOTE], cash=cash)

        symbols = [s.symbol for s in states]
        closes = await self._closes(symbols, sessions, day)
        notes = [CONFERENCE_NOTE]
        market_values = {}
        for state in states:
            price = closes.get(state.symbol)
            close = price[0] if price else state.avg_cost.quantize(D("0.01"))
            market_values[state.symbol] = to_money(D(state.shares) * close)
        equity = cash + sum(market_values.values())

        fills = await self.repo.list_paper_fills(account.id, epoch=account.epoch)
        opened = opened_holdings(fills, through=through or date.max)
        levels = await self._levels(account, opened)
        dividends = await self._dividends(symbols, day, cutoff)
        flags = await self._flags(symbols, cutoff)
        signal_service = SignalService(self.repo)  # no auto_sync: a read never queues a sync

        rows: list[ReviewPosition] = []
        unpriced: list[str] = []
        no_signal: list[str] = []
        for state in states:
            symbol = state.symbol
            price = closes.get(symbol)
            if price is None:
                unpriced.append(symbol)
            close, close_date, name = price or (state.avg_cost.quantize(D("0.01")), day, symbol)
            value = market_values[symbol]
            pnl = value - state.cost
            weight = _pct(value, equity) if equity > 0 else 0.0
            opened_on = opened.get(symbol, (None, set()))[0]
            stop, target = levels.get(symbol, (None, None))
            alerts: list[Alert | None] = []

            if price is not None:
                if stop is not None:
                    alerts.append(rules.stop_alert(close, stop, self.th))
                if target is not None:
                    alerts.append(rules.target_alert(close, target, self.th))
            if stop is None:
                alerts.append(rules.no_stop_alert())

            signal = await self._signal(signal_service, symbol, day, opened_on)
            if signal is None:
                no_signal.append(symbol)
            else:
                alerts.append(
                    rules.signal_alert(
                        signal.action, signal.score, signal.open_action, signal.open_score
                    )
                )

            if not is_etf_symbol(symbol):
                alerts.append(await self._flow(symbol, sessions, day, opened_on))
            for event in dividends.get(symbol, []):
                alerts.append(
                    rules.ex_date_alert(
                        kind=event[0],
                        ex_date=event[1],
                        sessions_away=event[2],
                        shares=state.shares,
                        cash_per_share=event[3],
                        stock_per_share=event[4],
                        th=self.th,
                    )
                )
            if symbol in flags:
                flag = flags[symbol]
                alerts.append(rules.risk_flag_alert(flag.kind, flag.end_date, flag.reason))
            alerts.append(rules.concentration_alert(weight, self.th))

            kept = rules.sort_alerts([a for a in alerts if a is not None])
            link = f"/stock/{symbol}"
            rows.append(
                ReviewPosition(
                    symbol=symbol,
                    name=name,
                    shares=state.shares,
                    lots=state.shares // BOARD_LOT,
                    odd_shares=state.shares % BOARD_LOT,
                    avg_cost=round(float(state.avg_cost), 2),
                    close=float(close),
                    close_date=close_date,
                    market_value=value,
                    unrealized_pnl=pnl,
                    unrealized_pct=_pct(pnl, state.cost) if state.cost else None,
                    weight_pct=weight,
                    opened_on=opened_on,
                    stop_loss=None if stop is None else float(stop),
                    take_profit=None if target is None else float(target),
                    stop_distance_pct=(
                        None if stop is None or price is None else rules.distance_pct(close, stop)
                    ),
                    target_distance_pct=(
                        None
                        if target is None or price is None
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
        rows.sort(
            key=lambda p: (
                rules.SEVERITY_RANK.get(p.severity or "", 3),
                -sum(1 for a in p.alerts if a.severity != "info"),
                -p.weight_pct,
                p.symbol,
            )
        )
        if unpriced:
            notes.append(
                f"{'、'.join(unpriced)} 查無收盤價，暫以成本價計算，不做停損與目標價提醒。"
            )
        if no_signal:
            notes.append(
                f"{'、'.join(no_signal)} 還沒有足夠的日線歷史（尚未追蹤），所以沒有量化訊號提醒。"
            )
        return HoldingsReview(
            account_id=str(account.id),
            as_of=day,
            requested_as_of=as_of,
            equity=equity,
            cash=cash,
            summary=summarize(rows),
            positions=rows,
            thresholds=ReviewThresholds(**self.th.__dict__),
            notes=notes,
        )

    def _empty(
        self,
        account: PaperAccountRecord,
        as_of: date | None,
        day: date | None,
        notes: list[str],
        *,
        cash: int = 0,
    ) -> HoldingsReview:
        return HoldingsReview(
            account_id=str(account.id),
            as_of=day or as_of or self.clock().astimezone(TAIPEI).date(),
            requested_as_of=as_of,
            equity=cash,
            cash=cash,
            summary=summarize([]),
            positions=[],
            thresholds=ReviewThresholds(**self.th.__dict__),
            notes=notes,
        )

    # --- storage reads -----------------------------------------------------------------

    async def _closes(
        self, symbols: list[str], sessions: list[date], day: date
    ) -> dict[str, tuple[Decimal, date, str]]:
        """Newest official close on or before ``day``: (close, its date, name) per symbol."""
        stocks = [s for s in symbols if not is_etf_symbol(s)]
        etfs = [s for s in symbols if is_etf_symbol(s)]
        rows: list = []
        if stocks:
            rows += await self.repo.list_market_stock_rows(stocks, sessions)
        if etfs:
            rows += await self.repo.list_etf_rows(etfs, as_of=day, sessions=3)
        best: dict[str, Any] = {}
        for row in rows:
            if row.trading_date <= day and (
                row.symbol not in best or row.trading_date >= best[row.symbol].trading_date
            ):
                best[row.symbol] = row
        return {
            s: (D(str(r.close)).quantize(D("0.01")), r.trading_date, r.name or s)
            for s, r in best.items()
        }

    async def _levels(
        self, account: PaperAccountRecord, opened: dict[str, tuple[date, set[UUID]]]
    ) -> dict[str, tuple[Decimal | None, Decimal | None]]:
        """Stop-loss and target of the newest accepted AI proposal behind each holding.

        A holding links to a proposal through the buy orders that filled since it was
        opened: the proposal's ``order_id`` is one of them. Manual buys carry no levels.
        """
        accepted, _ = await self.repo.list_paper_proposals(
            account.id,
            epoch=account.epoch,
            statuses=["accepted"],
            limit=PROPOSAL_PAGE,
            offset=0,
        )
        found: dict[str, tuple[Decimal | None, Decimal | None]] = {}
        for proposal in sorted(accepted, key=lambda p: (p.decided_at or p.created_at, str(p.id))):
            holding = opened.get(proposal.symbol)
            if holding is None or proposal.order_id not in holding[1]:
                continue
            found[proposal.symbol] = (
                _level(proposal.payload.get("stop_loss")),
                _level(proposal.payload.get("take_profit")),
            )
        return found

    async def _signal(
        self, service: SignalService, symbol: str, day: date, opened_on: date | None
    ) -> ReviewSignal | None:
        now = await self._snapshot(service, symbol, day)
        if now is None:
            return None
        then = await self._snapshot(service, symbol, opened_on) if opened_on else None
        return ReviewSignal(
            action=now.action.value,
            score=round(now.score, 1),
            open_action=None if then is None else then.action.value,
            open_score=None if then is None else round(then.score, 1),
        )

    @staticmethod
    async def _snapshot(service: SignalService, symbol: str, day: date) -> SignalSnapshot | None:
        try:
            return await service.analyze(symbol, as_of=day, persist=False)
        except ValueError:  # fewer bars than the engine needs, or none stored
            return None

    async def _flow(
        self, symbol: str, sessions: list[date], day: date, opened_on: date | None
    ) -> Alert | None:
        """Institutional net buying/selling (shares, total of the three) around the buy and now."""
        short, long = self.th.flow_short_sessions, self.th.flow_long_sessions
        if opened_on is None or len(sessions) < long:
            return None
        rows = {
            r.trading_date: r for r in await self.repo.list_market_stock_rows([symbol], sessions)
        }
        open_sessions = await self.repo.list_market_trading_dates(
            None, as_of=opened_on, limit=short
        )
        open_rows = await self.repo.list_market_stock_rows([symbol], open_sessions)
        return rules.flow_alert(
            _net([r.total_net for r in open_rows], short),
            _net([getattr(rows.get(d), "total_net", None) for d in sessions[:short]], short),
            _net([getattr(rows.get(d), "total_net", None) for d in sessions[:long]], long),
            self.th,
        )

    async def _dividends(
        self, symbols: list[str], day: date, cutoff: datetime
    ) -> dict[str, list[tuple[str, date, int, float | None, float | None]]]:
        """Upcoming ex-dates within the look-ahead window: (kind, date, sessions away,
        cash per share, stock per share) per symbol."""
        ahead: list[date] = []
        current = day
        for _ in range(self.th.ex_date_sessions):
            current = next_trading_day(current)
            ahead.append(current)
        events = await self.repo.list_dividend_events(symbols, ahead[0], ahead[-1], cutoff)
        found: dict[str, list] = {}
        seen: set[tuple[str, date]] = set()
        for event in events:
            key = (event.symbol, event.ex_date)
            if key in seen or event.ex_date not in ahead:
                continue
            seen.add(key)
            found.setdefault(event.symbol, []).append(
                (
                    event.kind,
                    event.ex_date,
                    ahead.index(event.ex_date) + 1,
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
