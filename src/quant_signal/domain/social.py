"""Domain types for the crowd layer (群眾面): PTT Stock board attention, aggregates only.

Rows keep no author and no post body; titles are short, truncated and deleted after a
retention period (the post row itself, with its category, date, matched symbols and counts,
stays so aggregates remain reproducible as of any past cutoff).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

SOURCE = "ptt_stock"
BOARD = "Stock"
OTHER_CATEGORY = "其他"
KNOWN_CATEGORIES = ("標的", "請益", "新聞", "心得", "閒聊", "情報", "公告")

Level = Literal["high", "normal", "low", "unknown"]


class SocialPost(BaseModel):
    """One board post as first seen on an index page."""

    post_id: str  # sha256(board + path), truncated
    board: str = BOARD
    category: str = OTHER_CATEGORY
    title: str | None = None  # <= 120 chars; cleared by the retention job
    is_reply: bool = False
    posted_at: datetime  # the post's own time (from its path), for the Taipei post date only
    post_date: date  # Taipei calendar date of ``posted_at``
    symbols: list[str] = Field(default_factory=list)
    fetch_key: str | None = None  # needed only to read the push counts; cleared after days
    first_seen_at: datetime
    available_at: datetime  # when WE first fetched it
    last_checked_at: datetime


class SocialObservation(BaseModel):
    """What one fetch showed about a post (a new row per change, never an overwrite)."""

    post_id: str
    available_at: datetime
    net_pushes: int | None = None  # the index figure, clamped (爆 = 100, XX = -100)
    pushes: int | None = None
    boos: int | None = None
    arrows: int | None = None


class SocialLatest(BaseModel):
    """The newest known figures of a post as of a cutoff."""

    net_pushes: int | None = None
    pushes: int | None = None
    boos: int | None = None
    arrows: int | None = None
    counts_at: datetime | None = None  # when the push/boo/arrow counts were observed


class SocialPostView(BaseModel):
    """A post as seen at a cutoff: what the aggregates are built from (no text)."""

    post_id: str
    post_date: date
    category: str
    is_reply: bool
    symbols: list[str]
    posted_at: datetime | None = None
    net_pushes: int | None = None
    pushes: int | None = None
    boos: int | None = None
    arrows: int | None = None


class PushCandidate(BaseModel):
    post_id: str
    fetch_key: str
    posted_at: datetime
    counts_at: datetime | None = None


class SocialRun(BaseModel):
    """The outcome of one scheduled run (also what budget and daily coverage are read from)."""

    slot: str  # "2026-11-29@09:40"
    started_at: datetime
    finished_at: datetime
    ok: bool
    pages: int = 0
    new_posts: int = 0
    matched: int = 0
    requests: int = 0
    blocked: bool = False
    note: str | None = None


class SocialStatus(BaseModel):
    last_fetched_at: datetime | None = None
    ok: bool | None = None
    blocked_until: datetime | None = None


class CrowdToday(BaseModel):
    posts: int = 0
    pushes: int = 0
    boos: int = 0
    comments: int = 0
    # Always 24 hours: the trailing 24 hours up to now when ``as_of`` is today (Taipei),
    # else the calendar day.
    window_hours: int = 24
    window_start: datetime | None = None


class CrowdWindow(BaseModel):
    days: int = 7
    posts: int = 0
    pushes: int = 0
    boos: int = 0


class CrowdAttention(BaseModel):
    z: float | None = None
    baseline_mean: float | None = None
    baseline_days: int = 0
    level: Level = "unknown"
    sudden: bool = False
    baseline_kind: Literal["trading", "non_trading", "all"] | None = None


class CrowdMood(BaseModel):
    push_ratio: float | None = None
    label: Literal["推多於噓", "噓多於推", "相當"] | None = None
    sample: int = 0


class CrowdDay(BaseModel):
    date: date
    posts: int | None = None
    pushes: int | None = None
    boos: int | None = None


class StockCrowd(BaseModel):
    symbol: str
    as_of: date
    data_through: datetime | None = None
    source: str = SOURCE
    today: CrowdToday = Field(default_factory=CrowdToday)
    window: CrowdWindow = Field(default_factory=CrowdWindow)
    attention: CrowdAttention = Field(default_factory=CrowdAttention)
    mood: CrowdMood = Field(default_factory=CrowdMood)
    categories: dict[str, int] = Field(default_factory=dict)
    history: list[CrowdDay] = Field(default_factory=list)
    notice: str | None = None


class CrowdRow(BaseModel):
    symbol: str
    name: str | None = None
    posts: int = 0
    window_posts: int = 0
    z: float | None = None
    push_ratio: float | None = None
    sample: int = 0
    level: Level = "unknown"
    sudden: bool = False


class CrowdTotals(BaseModel):
    posts: int = 0
    matched: int = 0
    unmatched: int = 0


class MarketCrowd(BaseModel):
    as_of: date
    data_through: datetime | None = None
    window_hours: int = 24
    window_start: datetime | None = None
    source: str = SOURCE
    most_discussed: list[CrowdRow] = Field(default_factory=list)
    sudden: list[CrowdRow] = Field(default_factory=list)
    totals: CrowdTotals = Field(default_factory=CrowdTotals)
    status: SocialStatus = Field(default_factory=SocialStatus)
    notice: str | None = None
