"""Daily holdings review (每日持股檢視): REST contract.

Everything is computed from stored data for one session; it informs and never trades.
Money is integer NT$, prices floats, percentages are in percent (1.38 = 1.38%).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

AlertSeverity = Literal["action", "watch", "info"]
AlertKind = Literal[
    "stop_loss",
    "take_profit",
    "no_stop",
    "signal_turn",
    "flow_reversal",
    "ex_date",
    "risk_flag",
    "concentration",
]


class ReviewAlert(BaseModel):
    kind: AlertKind
    severity: AlertSeverity
    message: str
    link: str  # the stock page, e.g. /stock/2330.TW


class ReviewSignal(BaseModel):
    action: str
    score: float
    open_action: str | None  # the signal on the day the position was opened
    open_score: float | None


class ReviewPosition(BaseModel):
    symbol: str
    name: str
    shares: int
    lots: int
    odd_shares: int
    avg_cost: float
    close: float | None  # None: no stored close, the values below use the average cost
    close_date: date | None  # the session ``close`` belongs to (may be older than the review day)
    market_value: int
    unrealized_pnl: int
    unrealized_pct: float | None
    weight_pct: float
    opened_on: date | None
    stop_loss: float | None  # from the AI proposal this holding was bought through
    take_profit: float | None
    stop_distance_pct: float | None  # (stop - close) / close; negative below the close
    target_distance_pct: float | None
    signal: ReviewSignal | None  # None: the stock has no stored daily history
    severity: AlertSeverity | None  # the most urgent alert; None when there are none
    alerts: list[ReviewAlert]
    link: str


class ReviewSummary(BaseModel):
    positions: int
    action: int  # holdings with at least one 需要處理 alert
    watch: int  # holdings whose worst alert is 留意
    info: int  # holdings with only 資訊 alerts
    quiet: int  # holdings without alerts
    text: str  # the one-line summary shown at the top


class ReviewThresholds(BaseModel):
    near_band_pct: float
    concentration_watch_pct: float
    concentration_action_pct: float
    ex_date_sessions: int
    ex_date_watch_sessions: int
    flow_short_sessions: int
    flow_long_sessions: int
    flow_min_volume_pct: float


class HoldingsReview(BaseModel):
    account_id: str
    as_of: date  # the session reviewed (the latest stored session on or before the request)
    requested_as_of: date | None
    equity: int
    cash: int
    summary: ReviewSummary
    positions: list[ReviewPosition]
    thresholds: ReviewThresholds
    notes: list[str]
