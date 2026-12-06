"""Week-by-week money flow per industry group (跨週族群資金流向).

A week is the trading sessions of one ISO week (Monday to Sunday); the week that is
still running is marked ``partial``. Institutional buying is valued like the sector
rotation view does: shares bought or sold times that day's close, summed over the
days. Every number is computed by deterministic code from the whole-market daily table.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

FlowSignal = Literal["accumulating", "distributing"]


class SectorFlowRules(BaseModel):
    """The thresholds behind the persistence ranking, so the page can state them."""

    min_weeks: int
    streak_ratio: float
    run_up_limit_pct: float
    list_size: int
    # A cell counts as buying or selling only if this share of its turnover has a report.
    min_coverage: float
    # Weeks with fewer sessions than this neither extend nor break a streak.
    short_week_sessions: int
    # A group whose top stock holds more than this share of its net flow, or that has fewer
    # than ``min_stocks`` stocks, gets no signal and is kept out of the two lists.
    concentration_share: float
    min_stocks: int


class SectorFlowWeekInfo(BaseModel):
    """One column of the grid."""

    week_start: date
    last_session: date
    # Sessions with rows, and sessions the trading calendar expects in the week.
    sessions: int
    expected_sessions: int
    # An expected session (up to the reference date) lacks TWSE or TPEx rows: shown, not counted.
    partial: bool
    # Fewer than ``short_week_sessions`` sessions (a holiday week): unknown for streaks.
    short: bool
    market_turnover_value: float
    # Share of the week's whole-market turnover that belongs to stocks with no industry.
    unclassified_share: float


class SectorFlowCell(BaseModel):
    """One industry group in one week. ``None`` means "not published", never zero."""

    week_start: date
    stock_count: int
    turnover_value: float
    turnover_share: float
    # This week's share minus the previous week's, as a fraction (0.01 = one point).
    turnover_share_change: float | None
    foreign_net_value: float | None
    trust_net_value: float | None
    dealer_net_value: float | None
    total_net_value: float | None
    # Share of the cell's turnover that has an institutional report. Below the rules' minimum
    # the net values are None (unknown), not a buy or sell.
    flow_coverage: float | None
    # Net institutional buying over the turnover of the days it was reported.
    net_share_of_turnover: float | None
    return_equal_pct: float | None
    return_weighted_pct: float | None


class SectorFlowGroup(BaseModel):
    code: str
    name: str
    stock_count: int
    cells: list[SectorFlowCell]
    # Over the complete weeks of the window (the partial week is shown but not counted).
    known_weeks: int
    buy_weeks: int
    sell_weeks: int
    # Consecutive weeks ending at the newest complete week: > 0 buying, < 0 selling.
    streak: int
    cumulative_net_value: float | None
    cumulative_net_share: float | None
    share_change: float | None
    run_up_pct: float | None
    score: float | None
    rank: int | None
    signal: FlowSignal | None
    # Weighted change of the share held by holders of more than 400 lots, in points.
    large_holder_change_pts: float | None
    large_holder_stocks: int
    large_holder_top_symbol: str | None
    large_holder_top_name: str | None
    large_holder_top_share: float | None
    # The stock with the largest absolute net flow over the window and its share of the sum of
    # the group's stocks' absolute net flows.
    top_stock_symbol: str | None
    top_stock_name: str | None
    top_stock_share: float | None
    # Too few stocks or one stock dominates: no signal, not in the lists.
    concentrated: bool


class SectorFlowHolderCoverage(BaseModel):
    """How much shareholding history exists, so "no change" is never confused with "no data"."""

    weeks_available: int
    weeks_needed: int
    first_date: date | None
    last_date: date | None
    ready: bool


class SectorFlowOverview(BaseModel):
    as_of: date | None
    weeks_requested: int
    data_through: date | None
    # Groups use the industry classification as of this date, also for past weeks.
    classification_date: date | None
    classification_ready: bool
    backfill_pending: bool
    weeks: list[SectorFlowWeekInfo]
    groups: list[SectorFlowGroup]
    inflow_codes: list[str] = Field(default_factory=list)
    outflow_codes: list[str] = Field(default_factory=list)
    holders: SectorFlowHolderCoverage
    rules: SectorFlowRules


class SectorFlowStock(BaseModel):
    symbol: str
    name: str
    market: str
    close: float
    net_value: float
    net_share_of_turnover: float | None
    window_return_pct: float | None
    turnover_value: float


class SectorFlowDetail(BaseModel):
    as_of: date | None
    weeks_requested: int
    data_through: date | None
    classification_date: date | None
    backfill_pending: bool
    weeks: list[SectorFlowWeekInfo]
    group: SectorFlowGroup | None
    top_buyers: list[SectorFlowStock]
    top_sellers: list[SectorFlowStock]
    holders: SectorFlowHolderCoverage
    rules: SectorFlowRules
