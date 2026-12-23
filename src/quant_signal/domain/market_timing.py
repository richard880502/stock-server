"""The quarter-line timing rule (大盤進退場): in or out, what flips it and its track record.
Percentages are percent (5.0 = 5%). ``None`` means "not enough history" or "has not happened"."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

from quant_signal.domain.market_position import IndexMarket, MovingAverage, YearHigh


class TimingSwitch(BaseModel):
    """The newest signal of the rule. The execution fields are None while it waits for the
    next session's close."""

    action: Literal["exit", "enter"]
    signal_date: date
    execution_date: date | None = None
    execution_close: float | None = None
    # The index from the execution close to the latest close.
    change_since_pct: float | None = None


class TimingThreshold(BaseModel):
    """Today's quarter line."""

    value: float
    # The latest close against the line.
    distance_pct: float
    # How far the index has to move from the latest close to reach the line.
    move_needed_pct: float


class RangeLow(BaseModel):
    close: float
    date: date


class TimingRoundTrip(BaseModel):
    """One executed exit and, unless still out, the re-entry that followed it."""

    exit_date: date
    exit_close: float
    entry_date: date | None = None
    entry_close: float | None = None
    # Buy-back price against the sale price: negative means it was bought back cheaper.
    diff_pct: float | None = None
    # Only while still out: the latest close against the sale price.
    open_diff_pct: float | None = None


class TimingSummary(BaseModel):
    exits: int  # executed exits, the unfinished one included
    cheaper: int
    average_saved_pct: float | None = None
    dearer: int
    average_extra_pct: float | None = None
    open: bool  # the last exit has not been bought back


class TimingPerformance(BaseModel):
    annualized_pct: float | None = None  # None under one year of history
    max_drawdown_pct: float
    in_market_pct: float


class TimingComparison(BaseModel):
    """The rule against holding throughout: price index only, no dividends."""

    start_date: date
    end_date: date
    rule: TimingPerformance
    buy_and_hold: TimingPerformance


class MarketTiming(BaseModel):
    market: IndexMarket
    window: int
    confirm: int
    cost_pct: float  # charged on each switch of the comparison
    # All None when nothing has been collected yet.
    as_of: date | None = None
    latest_close: float | None = None
    history_start: date | None = None
    history_sessions: int = 0
    averages: list[MovingAverage]
    # What the newest signal says; None with too little history for the rule to speak.
    state: Literal["holding", "cash"] | None = None
    last_switch: TimingSwitch | None = None
    # Sessions in a row on the side of the line that would flip the state, and how many more.
    streak_days: int | None = None
    days_needed: int | None = None
    threshold: TimingThreshold | None = None
    high: YearHigh | None = None
    low: RangeLow | None = None
    trips: list[TimingRoundTrip] = []
    summary: TimingSummary | None = None
    comparison: TimingComparison | None = None
