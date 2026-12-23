"""Reference prices of one stock or ETF from its daily rows. Pure: no I/O.

Earlier prices are expressed on today's price scale: closes are back-chained with the daily
returns (``daily_returns`` / ``adjusted_levels``, so an ex-dividend gap is not a fall) and each
day's high and low are scaled by that same day's ratio. Levels are aligned to legal ticks. They
are for reference only and are not part of any rule. Percentages are percent (5.0 = 5%).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import numpy as np

from quant_signal.domain.tw_trading import price_limits, round_to_tick_down
from quant_signal.quant.screener import adjusted_levels, daily_returns

SHORT_WINDOW = 20
LONG_WINDOW = 60
ATR_WINDOW = 14
PURCHASE_AMOUNT = 100_000.0


@dataclass(frozen=True)
class PriceRows:
    """Daily rows oldest first; ``change`` is against the day's reference price."""

    dates: list[date]
    close: np.ndarray
    change: np.ndarray
    high: np.ndarray
    low: np.ndarray


@dataclass(frozen=True)
class PriceLevels:
    close: float
    change_pct: float | None
    ma20: float | None
    ma60: float | None
    high60: float | None
    low60: float | None
    atr14_pct: float | None
    chase_line: float | None
    limit_up: float | None
    limit_down: float | None


def price_rows(
    rows: Sequence[tuple[date, float, float, float, float]], sessions: Sequence[date] = ()
) -> PriceRows:
    """``(date, close, change, high, low)`` rows. From the first row on, a session of
    ``sessions`` without a row is a no-trade day (the close carried forward, zero change)."""
    by_date = {row[0]: row for row in rows}
    out: list[tuple[date, float, float, float, float]] = []
    if by_date:
        first = min(by_date)
        for day in sorted(set(sessions) | set(by_date)):
            if day < first:
                continue
            row = by_date.get(day)
            if row is None:
                close = out[-1][1]
                row = (day, close, 0.0, close, close)
            out.append(row)
    columns = list(zip(*out, strict=True)) if out else [[] for _ in range(5)]
    dates, close, change, high, low = columns
    return PriceRows(
        list(dates),
        np.asarray(close, dtype=float),
        np.asarray(change, dtype=float),
        np.asarray(high, dtype=float),
        np.asarray(low, dtype=float),
    )


def _aligned(value: float, etf: bool) -> float:
    return float(round_to_tick_down(round(value, 6), etf=etf))


def price_levels(
    rows: PriceRows,
    *,
    etf: bool = False,
    limit_pct: Decimal | None = Decimal("0.10"),
    show_limits: bool = True,
) -> PriceLevels | None:
    """Levels after the newest row; None without any row. ``limit_pct`` None: no daily limit.
    ``show_limits`` False hides tomorrow's limits (the reference price will differ)."""
    if not rows.dates:
        return None
    returns = daily_returns(rows.close, rows.change)
    adjusted, _ = adjusted_levels(rows.close, returns)
    used = len(adjusted)  # earlier days cannot be linked when a return is unknown
    ratio = adjusted / rows.close[-used:]
    high = rows.high[-used:] * ratio
    low = rows.low[-used:] * ratio
    close = float(rows.close[-1])

    def mean(window: int) -> float | None:
        return _aligned(float(adjusted[-window:].mean()), etf) if used >= window else None

    atr = atr_pct = None
    if used > ATR_WINDOW:
        previous = adjusted[-ATR_WINDOW - 1 : -1]
        recent_high, recent_low = high[-ATR_WINDOW:], low[-ATR_WINDOW:]
        true_range = np.maximum.reduce(
            [
                recent_high - recent_low,
                np.abs(recent_high - previous),
                np.abs(recent_low - previous),
            ]
        )
        atr = float(true_range.mean())
        atr_pct = round(atr / close * 100, 2)

    limit_down = limit_up = None
    if limit_pct is not None:
        down, up = price_limits(close, etf=etf, pct=limit_pct)
        limit_down, limit_up = float(down), float(up)
    chase = None
    if atr is not None:
        chase = _aligned(close + atr if limit_up is None else min(close + atr, limit_up), etf)
    last = returns[-1]
    full = used >= LONG_WINDOW
    return PriceLevels(
        close=close,
        change_pct=None if np.isnan(last) else round(float(last) * 100, 2),
        ma20=mean(SHORT_WINDOW),
        ma60=mean(LONG_WINDOW),
        high60=_aligned(float(high[-LONG_WINDOW:].max()), etf) if full else None,
        low60=_aligned(float(low[-LONG_WINDOW:].min()), etf) if full else None,
        atr14_pct=atr_pct,
        chase_line=chase,
        limit_up=limit_up if show_limits else None,
        limit_down=limit_down if show_limits else None,
    )


def dip_price(close: float, dip_pct: float, *, etf: bool = False) -> float:
    """The price ``dip_pct`` (zero or negative) away from ``close``."""
    return _aligned(close * (1 + dip_pct / 100), etf)


def loss_per_100k(dip_pct: float, *, buy_pct: float, sell_pct: float) -> float:
    """NT$ lost on a NT$100,000 purchase sold ``dip_pct`` lower, both costs included."""
    paid = PURCHASE_AMOUNT * (1 + buy_pct / 100)
    got = PURCHASE_AMOUNT * (1 + dip_pct / 100) * (1 - sell_pct / 100)
    return round(paid - got, 0)
