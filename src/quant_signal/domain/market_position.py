"""Where a market index stands (大盤位置): distance from the one-year high, the rebound,
the moving averages and the current up or down phase. ``None`` means "not enough history"."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

IndexMarket = Literal["TW", "TWO"]


class IndexReportRefused(RuntimeError):
    """The exchange answered, but not with the report asked for: nothing may be recorded."""


class IndexClose(BaseModel):
    """The official close of a market index on one session."""

    market: IndexMarket
    trading_date: date
    close: float
    source: str
    available_at: datetime


class YearHigh(BaseModel):
    """The highest close of the window and the distance of the latest close from it."""

    close: float
    date: date
    distance_pct: float


class SinceHighLow(BaseModel):
    """The lowest close since that high and the rebound from it."""

    close: float
    date: date
    rebound_pct: float


class MovingAverage(BaseModel):
    window: int
    value: float | None
    distance_pct: float | None


class MarketPhase(BaseModel):
    """The running zigzag phase: a turn counts after a 15% move against the running extreme."""

    direction: Literal["up", "down"]
    start_date: date
    start_close: float
    change_pct: float


class MarketPosition(BaseModel):
    market: IndexMarket
    # Both None when nothing has been collected yet.
    latest_date: date | None = None
    latest_close: float | None = None
    # Sessions of unbroken history behind the numbers below.
    history_sessions: int = 0
    high: YearHigh | None = None
    low_since_high: SinceHighLow | None = None
    averages: list[MovingAverage]
    phase: MarketPhase | None = None
