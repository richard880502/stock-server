"""Signals and trades of a rulebook, one session at a time (spec section 3).

Pure: the history replay (statistics) and the live record call the same ``advance_trade``, so
they cannot disagree. A trade starts on a weekly review day (``new_trade``) and is advanced once
per session, the review day included. Every decision uses that session's close and earlier
ones only; an order made after one close is filled at a later close.

Returns are daily ``change / (close - change)`` (``nan``: no quote), so an ex-dividend gap is
not a fall. ``net_return_pct`` of a sale is ``growth x (1 - sell cost) / (1 + buy cost) - 1``;
a trade sold in parts is the fraction-weighted sum of its parts.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import numpy as np

from quant_signal.domain.playbook import (
    MaBreakExit,
    MarketOffExit,
    PlaybookTradeRecord,
    Rulebook,
    TradeCost,
    TradeState,
)
from quant_signal.domain.tw_trading import MAX_DAILY_MOVE
from quant_signal.quant.playbook_rules import (
    ExitContext,
    ExitSignal,
    exit_signal,
    is_entry_review,
    restarts_clock,
)

# A session that moved this much counts as locked at the limit: no buying at limit-up, no
# selling at limit-down.
LIMIT_MOVE = 0.095
# This many sessions in a row without a quote end a held trade at its last price (delisted or
# suspended for good). Shorter gaps only postpone the order.
NO_QUOTE_SESSIONS = 20


@dataclass(frozen=True)
class Session:
    """What is known after one close about one trade's stock."""

    day: date
    ret: float  # nan: no quote
    exposure: float  # of the market rule
    is_review_day: bool = False
    rank: int | None = None  # in the trade's setup on a review day; None: not ranked
    close: float | None = None  # unadjusted, only recorded
    # Adjusted closes up to today, oldest first; needed by a ``ma_break`` exit only.
    levels: Sequence[float] | np.ndarray = ()


@dataclass(frozen=True)
class Sale:
    """One executed (partial) sale."""

    day: date
    fraction: float  # of the original position
    growth: float  # adjusted price at the sale over the entry price
    kind: str


@dataclass(frozen=True)
class Trade:
    setup: str
    symbol: str
    review_date: date
    state: TradeState = "pending"
    signal_date: date | None = None
    entry_date: date | None = None
    entry_close: float | None = None
    exit_date: date | None = None
    exit_close: float | None = None
    exit_reason: str | None = None  # an exit kind, or "no_quote"
    net_return_pct: float | None = None  # so far, for an open trade
    mae_pct: float | None = None  # lowest close against the entry close, zero or negative
    sessions: int = 0  # held since the entry close
    baseline_pct: float | None = None  # filled by ``playbook_odds.with_baseline``
    # The rest is the state needed to carry the trade on (stored as ``progress``).
    last_day: date | None = None
    waited: int = 0  # sessions since the review day, while pending
    signalled: bool = False  # the market ever allowed buying it
    clock: int = 0  # sessions the time stop counts
    growth: float = 1.0
    low: float = 1.0
    missing: int = 0  # sessions in a row without a quote
    last_close: float | None = None
    order: ExitSignal | None = None  # to be sold at the next possible close
    sales: tuple[Sale, ...] = field(default_factory=tuple)

    @property
    def finished(self) -> bool:
        return self.state not in ("pending", "open")


def new_trade(setup: str, symbol: str, review_date: date) -> Trade:
    """A listed stock on a review day. Advance it with that day's session first."""
    return Trade(setup=setup, symbol=symbol, review_date=review_date)


def net_return_pct(trade: Trade, cost: TradeCost) -> float:
    """Sold parts at their sale price, the rest at the latest price, costs included."""
    ratio = (1 - cost.sell_pct / 100) / (1 + cost.buy_pct / 100)
    total = sum(sale.fraction * (sale.growth * ratio - 1) for sale in trade.sales)
    rest = 1 - sum(sale.fraction for sale in trade.sales)
    if rest > 1e-9:
        total += rest * (trade.growth * ratio - 1)
    return total * 100


def advance_trade(
    trade: Trade, session: Session, rulebook: Rulebook, *, ignore_market: bool = False
) -> Trade:
    """The trade after one more session. A finished trade, and a session already seen, leave
    it unchanged. ``ignore_market`` buys whatever the market rule says and never sells for it."""
    if trade.finished or (trade.last_day is not None and session.day <= trade.last_day):
        return trade
    if trade.state == "pending":
        return _advance_pending(trade, session, rulebook, ignore_market)
    return _advance_open(trade, session, rulebook, ignore_market)


def review_close(
    trade: Trade, session: Session, rulebook: Rulebook, *, ignore_market: bool = False
) -> Trade:
    """An open trade judged again after its newest session turned out to be a review day (a
    week that ended early is only known to have ended later). Changes the clock and the
    order only; every other trade, or session, is returned unchanged."""
    if trade.state != "open" or trade.last_day != session.day:
        return trade
    return _after_close(trade, session, rulebook, ignore_market)


def _quoted(session: Session) -> bool:
    return math.isfinite(session.ret)


def _close_of(session: Session) -> float | None:
    close = session.close
    return float(close) if close is not None and math.isfinite(close) else None


def _advance_pending(
    trade: Trade, session: Session, rulebook: Rulebook, ignore_market: bool
) -> Trade:
    waited = 0 if session.day == trade.review_date else trade.waited + 1
    trade = replace(trade, last_day=session.day, waited=waited)
    valid = rulebook.entry.valid_sessions
    # An order from an earlier close: fill it unless there is no quote or it is at limit-up.
    if (
        trade.signal_date is not None
        and waited <= valid
        and _quoted(session)
        and session.ret < LIMIT_MOVE
    ):
        entered = replace(
            trade,
            state="open",
            entry_date=session.day,
            entry_close=_close_of(session),
            last_close=_close_of(session),
            mae_pct=0.0,
        )
        return _after_close(entered, session, rulebook, ignore_market)
    if waited >= valid:
        return replace(trade, state="unfilled")
    if ignore_market or session.exposure > 0:
        return replace(trade, signal_date=trade.signal_date or session.day, signalled=True)
    return replace(trade, signal_date=None)  # the market turned off before it was bought


def _advance_open(
    trade: Trade, session: Session, rulebook: Rulebook, ignore_market: bool
) -> Trade:
    quoted = _quoted(session)
    if quoted and abs(session.ret) > MAX_DAILY_MOVE:
        # Beyond the daily limit: the prices before and after are not comparable.
        return replace(
            trade, state="void", last_day=session.day, order=None, net_return_pct=None
        )
    growth = trade.growth * (1 + session.ret) if quoted else trade.growth
    low = min(trade.low, growth)
    close = _close_of(session)
    trade = replace(
        trade,
        last_day=session.day,
        sessions=trade.sessions + 1,
        clock=trade.clock + 1,
        growth=growth,
        low=low,
        mae_pct=(low - 1) * 100,
        missing=0 if quoted else trade.missing + 1,
        last_close=close if close is not None else trade.last_close,
    )
    if trade.missing >= NO_QUOTE_SESSIONS:
        rest = 1 - sum(sale.fraction for sale in trade.sales)
        return _sell(trade, ExitSignal("no_quote", rest), session.day, rulebook)
    if trade.order is not None and quoted and session.ret > -LIMIT_MOVE:
        trade = _sell(trade, trade.order, session.day, rulebook)
        if trade.finished:
            return trade
    return _after_close(trade, session, rulebook, ignore_market)


def _sell(trade: Trade, order: ExitSignal, day: date, rulebook: Rulebook) -> Trade:
    rest = 1 - sum(sale.fraction for sale in trade.sales)
    fraction = min(order.fraction, rest)
    everything = order.fraction >= 1 or rest - fraction <= 1e-9
    if everything:
        fraction = rest
    sales = (*trade.sales, Sale(day, fraction, trade.growth, order.kind))
    trade = replace(trade, sales=sales, order=None)
    if everything:
        trade = replace(
            trade,
            state="closed",
            exit_date=day,
            exit_close=trade.last_close,
            exit_reason=order.kind,
        )
    return replace(trade, net_return_pct=net_return_pct(trade, rulebook.cost))


def _after_close(
    trade: Trade, session: Session, rulebook: Rulebook, ignore_market: bool
) -> Trade:
    """Restart the clock of a relisted stock, then check the exits."""
    rules = [
        rule for rule in rulebook.exits if not (ignore_market and isinstance(rule, MarketOffExit))
    ]
    setup = next(setup for setup in rulebook.setups if setup.key == trade.setup)
    if any(
        restarts_clock(
            rule, is_review_day=session.is_review_day, rank=session.rank, top_n=setup.top_n
        )
        for rule in rules
    ):
        trade = replace(trade, clock=0)
    signal = exit_signal(
        rules,
        ExitContext(
            exposure=session.exposure,
            is_review_day=session.is_review_day,
            rank=session.rank,
            keep_top=setup.keep_top,
            sessions_held=trade.clock,
            return_pct=(trade.growth - 1) * 100,
            levels=session.levels,
            partial_taken=bool(trade.sales),
        ),
    )
    # An order stands once made; only a sale of everything replaces a partial one.
    if signal is not None and (trade.order is None or signal.fraction >= 1 > trade.order.fraction):
        trade = replace(trade, order=signal)
    return replace(trade, net_return_pct=net_return_pct(trade, rulebook.cost))


# --------------------------------------------------------------------------- stored form


def record_fields(trade: Trade) -> dict[str, Any]:
    """The values of a ``PlaybookTradeRecord`` this module owns (``progress`` included)."""
    names = (
        "state",
        "signal_date",
        "entry_date",
        "entry_close",
        "exit_date",
        "exit_close",
        "exit_reason",
        "net_return_pct",
        "mae_pct",
        "sessions",
    )
    order = trade.order
    progress = {
        "last_day": None if trade.last_day is None else trade.last_day.isoformat(),
        "waited": trade.waited,
        "signalled": trade.signalled,
        "clock": trade.clock,
        "growth": trade.growth,
        "low": trade.low,
        "missing": trade.missing,
        "last_close": trade.last_close,
        "order": None if order is None else {"kind": order.kind, "fraction": order.fraction},
        "sales": [
            {
                "day": sale.day.isoformat(),
                "fraction": sale.fraction,
                "growth": sale.growth,
                "kind": sale.kind,
            }
            for sale in trade.sales
        ],
    }
    return {**{name: getattr(trade, name) for name in names}, "progress": progress}


def trade_from_record(record: PlaybookTradeRecord) -> Trade:
    """The inverse of ``record_fields``. A record without ``progress`` has seen no session."""
    progress = dict(record.progress)
    if progress.get("last_day") is not None:
        progress["last_day"] = date.fromisoformat(progress["last_day"])
    if progress.get("order") is not None:
        progress["order"] = ExitSignal(**progress["order"])
    progress["sales"] = tuple(
        Sale(**{**sale, "day": date.fromisoformat(sale["day"])})
        for sale in progress.get("sales", [])
    )
    return Trade(
        setup=record.setup,
        symbol=record.symbol,
        review_date=record.review_date,
        state=record.state,
        signal_date=record.signal_date,
        entry_date=record.entry_date,
        entry_close=record.entry_close,
        exit_date=record.exit_date,
        exit_close=record.exit_close,
        exit_reason=record.exit_reason,
        net_return_pct=record.net_return_pct,
        mae_pct=record.mae_pct,
        sessions=record.sessions,
        baseline_pct=record.baseline_pct,
        **progress,
    )


# --------------------------------------------------------------------------- replay


@dataclass(frozen=True)
class History:
    """The stored past a rulebook is replayed on."""

    sessions: Sequence[date]  # ascending
    returns: Mapping[str, np.ndarray]  # per symbol, aligned to ``sessions``; nan: no quote
    exposure: Sequence[float] | np.ndarray  # of the market rule, aligned to ``sessions``
    # Per setup key and review day, each ranked symbol's place (1 is best), down to
    # ``keep_top`` at least. A day is a review day of a setup when it has an entry here.
    ranks: Mapping[str, Mapping[date, Mapping[str, int]]]
    closes: Mapping[str, np.ndarray] = field(default_factory=dict)  # unadjusted, optional
    # Per review day, the listed symbols an avoid rule keeps out.
    avoided: Mapping[date, Collection[str]] = field(default_factory=dict)


def replay(rulebook: Rulebook, history: History, *, ignore_market: bool = False) -> list[Trade]:
    """Every trade of every setup, in the order opened. A stock is not opened again in the same
    setup while its trade is unfinished. ``ignore_market`` is the comparison: only the lists of
    review days on which the market rule said no, bought anyway."""
    lists = {setup.key: history.ranks.get(setup.key, {}) for setup in rulebook.setups}
    review_days = set().union(*lists.values())
    wants_levels = any(isinstance(rule, MaBreakExit) for rule in rulebook.exits)
    levels: dict[str, tuple[int, np.ndarray]] = {}
    trades: list[Trade] = []
    unfinished: dict[tuple[str, str], int] = {}  # (setup, symbol) -> place in ``trades``
    previous_review: date | None = None

    def session_of(trade: Trade, index: int, day: date) -> Session:
        symbol = trade.symbol
        series = history.returns.get(symbol)
        closes = history.closes.get(symbol)
        ranked = lists[trade.setup].get(day)
        held: np.ndarray | tuple[()] = ()
        if wants_levels and series is not None:
            if symbol not in levels:
                levels[symbol] = _levels(series)
            first, chain = levels[symbol]
            held = chain[first : index + 1]
        return Session(
            day=day,
            ret=math.nan if series is None else float(series[index]),
            exposure=float(history.exposure[index]),
            is_review_day=ranked is not None,
            rank=None if ranked is None else ranked.get(symbol),
            close=None if closes is None else float(closes[index]),
            levels=held,
        )

    def step(key: tuple[str, str], index: int, day: date) -> None:
        place = unfinished[key]
        trade = advance_trade(
            trades[place],
            session_of(trades[place], index, day),
            rulebook,
            ignore_market=ignore_market,
        )
        trades[place] = trade
        if trade.finished:
            del unfinished[key]

    for index, day in enumerate(history.sessions):
        for key in list(unfinished):
            step(key, index, day)
        if day not in review_days:
            continue
        opens = is_entry_review(rulebook.entry, day, previous_review)
        previous_review = day
        if not opens or (ignore_market and history.exposure[index] > 0):
            continue
        avoided = history.avoided.get(day, ())
        for setup in rulebook.setups:
            ranked = lists[setup.key].get(day, {})
            for symbol, rank in sorted(ranked.items(), key=lambda item: (item[1], item[0])):
                key = (setup.key, symbol)
                if rank > setup.top_n or symbol in avoided:
                    continue
                if key in unfinished:
                    held_trade = trades[unfinished[key]]
                    # Never bought and never allowed to be: the newer list replaces it.
                    if held_trade.state != "pending" or held_trade.signalled:
                        continue
                    trades[unfinished[key]] = new_trade(setup.key, symbol, day)
                else:
                    unfinished[key] = len(trades)
                    trades.append(new_trade(setup.key, symbol, day))
                step(key, index, day)
    return trades


def _levels(returns: np.ndarray) -> tuple[int, np.ndarray]:
    """(first quoted session, adjusted closes chained forwards from the start)."""
    quoted = np.flatnonzero(np.isfinite(returns))
    first = int(quoted[0]) if quoted.size else len(returns)
    return first, np.cumprod(1.0 + np.nan_to_num(returns))
