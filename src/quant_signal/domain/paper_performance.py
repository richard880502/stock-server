"""Paper-trading performance report (模擬交易績效報表): the REST contract.

Percentages are in percent (1.5 = 1.5%); ``win_rate`` is a ratio (0.6 = 60%). Money is
integer or two-decimal NT$. Loss figures are negative.
"""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

PerformanceWindow = Literal["all", "1m", "3m", "ytd"]


class PerformancePoint(BaseModel):
    date: date
    equity: int
    # Time-weighted index of the account (100 at the first point; deposits and withdrawals
    # are neither gain nor loss) and the 加權指數 rebased to 100 at its first close here.
    account_index: float
    benchmark_index: float | None
    net_transfer: int = 0  # deposits - withdrawals of this point's window
    drawdown_pct: float  # <= 0: the account's distance below its running peak
    # The first point of the series is the base: the close before the window (or the opening
    # cash on the day before the first snapshot), where both indexes are 100.
    base: bool = False


class DrawdownInfo(BaseModel):
    depth_pct: float  # <= 0
    peak_date: date | None
    trough_date: date | None
    recovered: bool
    recovered_date: date | None
    current_pct: float


class ReturnSummary(BaseModel):
    start: date | None  # first trading day of the window (the base is the day before)
    end: date | None
    base_date: date | None  # the close both indexes are 100 at
    # Time-weighted, from the base close to ``end``; the same chaining as the account
    # header's total return (an ``all`` window starts from the opening cash).
    account_return_pct: float | None
    # The next four cover the SAME period: ``compared_from`` (the base day, or the first day
    # with an index close when the base day has none) through ``compared_through``, the last
    # day on which the index close exists. Null when the index has no close in the window.
    compared_from: date | None
    compared_through: date | None
    compared_account_return_pct: float | None
    benchmark_return_pct: float | None
    excess_pct: float | None  # compared account return minus benchmark
    benchmark_note: str | None  # plain note when the index is missing for part of the window
    account_drawdown: DrawdownInfo | None
    benchmark_drawdown: DrawdownInfo | None


class ClosedTradeOut(BaseModel):
    symbol: str
    opened_on: date
    closed_on: date
    holding_days: int
    cost: int
    trading_pnl: int
    dividends: int
    pnl: int
    pnl_pct: float | None
    origin: Literal["ai", "manual", "playbook", "mixed"]


class TradeStatsOut(BaseModel):
    count: int
    wins: int
    losses: int
    flats: int
    win_rate: float | None
    avg_win: float | None
    avg_loss: float | None
    avg_win_pct: float | None
    avg_loss_pct: float | None
    payoff_ratio: float | None
    profit_factor: float | None  # null while there is no losing trade
    expectancy: float | None
    expectancy_pct: float | None
    avg_holding_days: float | None
    total_pnl: int
    best: ClosedTradeOut | None
    worst: ClosedTradeOut | None


class HistogramBucket(BaseModel):
    lo: float | None  # percent, inclusive; null = open below
    hi: float | None  # percent, exclusive; null = open above
    count: int


class OriginStats(BaseModel):
    """The same statistics split by who decided: an accepted AI proposal on every order of
    the trade, the user on every order, or a mix (bought on a proposal, sold by hand...)."""

    ai: TradeStatsOut
    playbook: TradeStatsOut  # placed by the site (規則追蹤帳戶)
    manual: TradeStatsOut
    mixed: TradeStatsOut


class Sample(BaseModel):
    closed_trades: int
    equity_days: int
    min_trades: int
    min_days: int
    enough_trades: bool
    enough_days: bool
    open_positions: int  # still held: in no trade statistic until sold


class InsightOut(BaseModel):
    code: str
    text: str


class PerformanceReport(BaseModel):
    account_id: UUID
    window: PerformanceWindow
    since: date | None  # the window's first calendar day; null for since inception
    as_of: date
    sample: Sample
    returns: ReturnSummary
    points: list[PerformancePoint]
    trades: TradeStatsOut
    by_origin: OriginStats
    histogram: list[HistogramBucket]
    recent_trades: list[ClosedTradeOut]  # newest close first, at most RECENT_TRADES
    insights: list[InsightOut]
    notes: list[str]  # how the figures are windowed, in plain words
