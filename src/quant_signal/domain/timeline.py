"""The announcement-and-coverage timeline (公告與報導時間軸) of one stock, and its market list.

Official disclosures and media reports of one company on a single time line, with the media
reports about the same thing grouped under the announcement and the price around it. This is a
display and measurement feature: nothing here feeds an AI prompt or a score.

Times are UTC instants; ``session`` fields are trading dates. Returns are percentages
(1.5 = 1.5%). ``lead_hours`` is positive when the first linked media report came out *before*
the announcement.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

EntryKind = Literal["official", "media"]
# Which timestamp ``TimelineEntry.at`` carries: the exchange's announcement time, the
# publisher's own time, or the moment this system first held the row (when the publisher's
# time is missing, in the future or only a date).
TimeBasis = Literal["announced", "published", "first_seen"]
GroupKind = Literal["linked", "official_only", "media_only"]
LeadLabel = Literal["media_first", "official_first", "simultaneous"]

LABEL_TEXT: dict[str, str] = {
    "media_first": "先見報",
    "official_first": "先公告",
    "simultaneous": "同時",
}


class TimelineEntry(BaseModel):
    key: str
    kind: EntryKind
    at: datetime
    time_basis: TimeBasis
    # When this system first held the row; the point-in-time filter is on this, not on ``at``.
    first_seen_at: datetime
    # The trading session the item falls into (after the 13:30 close, or on a day the
    # exchange is closed: the next session).
    session: date
    title: str
    source: str
    url: str | None = None
    # official entries only
    event_kind: Literal["material", "ex_rights"] | None = None
    category: str | None = None
    polarity: str | None = None
    # media entries only: the publisher's time is a date without a clock time
    date_only: bool = False


class PriceWindow(BaseModel):
    """Cumulative return of the stock and of the market average over some sessions."""

    stock_pct: float | None = None
    market_pct: float | None = None
    excess_pct: float | None = None
    # Sessions with a price (``expected`` is how many the window should have).
    sessions: int = 0
    expected: int = 0


class GroupPrice(BaseModel):
    session: date
    # The stock's and the market average's return on that session (None: no price yet).
    session_return_pct: float | None = None
    market_session_pct: float | None = None
    before: PriceWindow
    after: PriceWindow


class TimelineGroup(BaseModel):
    id: str
    kind: GroupKind
    official: TimelineEntry | None = None
    media: list[TimelineEntry] = Field(default_factory=list)
    # The earliest item of the group and the session it falls into.
    first_at: datetime
    session: date
    # Linked groups only.
    label: LeadLabel | None = None
    label_text: str | None = None
    lead_hours: float | None = None
    # The first media time is only a date: the lead is approximate.
    approximate: bool = False
    price: GroupPrice | None = None


class CrowdDay(BaseModel):
    date: date
    posts: int


class TimelineSummary(BaseModel):
    # 重大訊息 in the window (ex-rights schedule rows are not counted: they carry no
    # announcement time).
    official_events: int
    with_media: int
    media_first: int
    official_first: int
    simultaneous: int
    # Median of ``lead_hours`` over the groups with media; None without any.
    median_lead_hours: float | None = None
    media_items: int
    # Media reports not linked to any announcement (the bulk of coverage for a big company).
    unlinked_media: int = 0


class StockTimeline(BaseModel):
    symbol: str
    name: str | None = None
    as_of: date
    days: int
    window_start: date
    data_through: datetime | None = None
    summary: TimelineSummary
    scope: Literal["all", "official"] = "all"
    # Groups in this ``scope`` (``groups`` holds the newest ``limit`` of them).
    total_groups: int
    groups: list[TimelineGroup]
    crowd: list[CrowdDay] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class MediaFirstRow(BaseModel):
    symbol: str
    name: str | None = None
    official: TimelineEntry
    first_media: TimelineEntry
    media_count: int
    lead_hours: float
    # The stock's cumulative return (and excess over the market average) from the session of
    # the first media report up to the session before the announcement's own session; None
    # when both fall in the same session.
    pre_move: PriceWindow | None = None


class MediaFirstList(BaseModel):
    as_of: date
    days: int
    min_lead_hours: float
    total: int
    offset: int
    limit: int
    rows: list[MediaFirstRow]
    notes: list[str] = Field(default_factory=list)


class TimelinePrices(BaseModel):
    """Raw price inputs of the timeline: closes and changes per symbol, market mean returns."""

    # symbol -> [(trading_date, close, change)] oldest first
    stock: dict[str, list[tuple[date, float, float]]] = Field(default_factory=dict)
    # trading_date -> equal-weight mean of every listed stock's daily return (ratio)
    market: dict[date, float] = Field(default_factory=dict)
