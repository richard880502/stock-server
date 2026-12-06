"""Price context of the timeline: the stock against the market average around a session.

Pure functions over per-session returns. A stock's daily return follows
``quant.screener.daily_returns`` (``change / (close - change)``); the market average is the
equal-weight mean over every listed stock that session, computed by the repository. Sessions
are the dates the price table holds up to the as-of day, so a recent item simply has fewer
(or no) sessions after it: nothing is filled in.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import date

import numpy as np

from quant_signal.domain.timeline import GroupPrice, PriceWindow
from quant_signal.quant.screener import daily_returns

BEFORE_SESSIONS = 3
AFTER_SESSIONS = 5


def stock_returns(rows: list[tuple[date, float, float]]) -> dict[date, float]:
    """``{trading_date: daily return}`` from ``(date, close, change)`` rows (ratios)."""
    if not rows:
        return {}
    close = np.array([r[1] for r in rows], dtype=float)
    change = np.array([r[2] for r in rows], dtype=float)
    values = daily_returns(close, change)
    return {r[0]: float(v) for r, v in zip(rows, values, strict=True) if not math.isnan(v)}


def _pct(value: float) -> float:
    return round(value * 100.0, 2)


def window_move(
    dates: list[date], stock: dict[date, float], market: dict[date, float], expected: int
) -> PriceWindow:
    """Cumulative stock and market return over the sessions in ``dates`` that have both."""
    usable = [d for d in dates if d in stock and d in market]
    if not usable:
        return PriceWindow(sessions=0, expected=expected)
    grown = math.prod(1.0 + stock[d] for d in usable) - 1.0
    market_grown = math.prod(1.0 + market[d] for d in usable) - 1.0
    return PriceWindow(
        stock_pct=_pct(grown),
        market_pct=_pct(market_grown),
        excess_pct=_pct(grown - market_grown),
        sessions=len(usable),
        expected=expected,
    )


def group_price(
    session: date, stock: dict[date, float], market: dict[date, float]
) -> GroupPrice:
    """Return on ``session`` and the 3 sessions before / 5 after, against the market."""
    sessions = sorted(market)
    start = bisect_left(sessions, session)
    stop = bisect_right(sessions, session)
    before = sessions[max(0, start - BEFORE_SESSIONS) : start]
    after = sessions[stop : stop + AFTER_SESSIONS]
    on_day = stock.get(session)
    market_day = market.get(session)
    # no stock traded on a session that later sessions follow: the exchange was closed
    closed = session not in market and bool(sessions) and sessions[-1] > session
    return GroupPrice(
        session=session,
        closed=closed,
        session_return_pct=_pct(on_day) if on_day is not None else None,
        market_session_pct=_pct(market_day) if market_day is not None else None,
        before=window_move(before, stock, market, BEFORE_SESSIONS),
        after=window_move(after, stock, market, AFTER_SESSIONS),
    )


def pre_move(
    first_session: date, official_session: date, stock: dict[date, float], market: dict[date, float]
) -> PriceWindow | None:
    """Move from the first report's session up to the session before the announcement's.

    None when both fall in the same session (nothing happened in between).
    """
    if first_session >= official_session:
        return None
    dates = [d for d in sorted(market) if first_session <= d < official_session]
    return window_move(dates, stock, market, len(dates))
