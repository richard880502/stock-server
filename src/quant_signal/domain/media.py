"""Domain models of the media layer (媒體面): stored rows and the read-API shapes.

Everything here is attention and tone of Taiwan financial news headlines, never a signal.
Rows keep ``available_at`` (when this system first held them); aggregates for a day are
append-only revisions, so "the aggregate of day D as known at time T" is a plain read.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

Label = Literal["bullish", "neutral", "bearish"]
AttentionLevel = Literal["high", "normal", "low", "unknown"]
# Which covered days the attention baseline was built from: the same kind of day as the
# current window (trading / non-trading), or every covered day when fewer than 5 of that kind.
BaselineKind = Literal["trading", "non_trading", "all"]
# The current window of a ``today`` block is always 24 hours long: the trailing 24 hours up to
# now when ``as_of`` is today (Taipei), else the calendar day 00:00-24:00 Taipei.
WINDOW_HOURS = 24
ToneLabel = Literal["偏多", "中性", "偏空"]
Coverage = Literal["feeds", "search", "none"]

HEADLINE_MAX_CHARS = 120
# A headline that names more companies than this is a round-up: only the first ones count.
MAX_SYMBOLS_PER_HEADLINE = 5
# Fewer classified items than this and the tone is hidden (a ratio of 3 items is noise).
MIN_TONE_SAMPLE = 5


class FeedNewsItem(BaseModel):
    """One headline from a whole feed, filed under one matched symbol (no instruments row)."""

    symbol: str
    headline: str = Field(max_length=HEADLINE_MAX_CHARS)
    headline_hash: str = Field(max_length=40)
    url: str
    source: str = Field(max_length=64)
    published_at: datetime
    sentiment_label: Label | None = None
    sentiment_score: float | None = Field(default=None, ge=-1, le=1)
    available_at: datetime
    classified_at: datetime | None = None
    # Missing/invalid model answers so far; at ``MAX_CLASSIFY_FAILURES`` the row is left alone.
    classify_failures: int = Field(default=0, ge=0)


class MediaRawRow(BaseModel):
    """A raw headline from either table, reduced to what aggregation and listing need."""

    symbol: str
    headline: str
    headline_hash: str
    url: str
    source: str
    published_at: datetime
    available_at: datetime
    label: Label | None = None
    classified_at: datetime | None = None


class NewsDaily(BaseModel):
    """Aggregate of one symbol's headlines published on one Taipei day, one revision."""

    symbol: str
    day: date
    revision: int = Field(ge=1)
    count: int = Field(ge=0)
    bullish: int = Field(ge=0)
    neutral: int = Field(ge=0)
    bearish: int = Field(ge=0)
    unclassified: int = Field(ge=0)
    sources: int = Field(ge=0)
    # Sorted, comma-joined publisher keys, so a window can count distinct publishers.
    source_keys: str = ""
    # The newest event (arrival or classification) among the rows this revision was built from.
    available_at: datetime

    def same_figures(self, other: NewsDaily) -> bool:
        return (
            self.count,
            self.bullish,
            self.neutral,
            self.bearish,
            self.unclassified,
            self.source_keys,
        ) == (
            other.count,
            other.bullish,
            other.neutral,
            other.bearish,
            other.unclassified,
            other.source_keys,
        )


class FeedState(BaseModel):
    """Poll bookkeeping of one feed (or of the search source), kept across restarts."""

    url: str
    source: str
    last_attempt_at: datetime | None = None
    last_ok_at: datetime | None = None
    last_status: Literal["ok", "not_modified", "error", "blocked"] | None = None
    last_http: int | None = None
    last_items: int = 0
    blocked_until: datetime | None = None
    etag: str | None = None
    last_modified: str | None = None
    requests_day: date | None = None
    requests_count: int = 0
    # First successful poll ever (coverage of the whole-feed path begins here).
    first_ok_at: datetime | None = None
    # Consecutive failed/refused polls and the earliest next attempt they allow.
    error_streak: int = 0
    retry_after: datetime | None = None


# --- read API -----------------------------------------------------------------------------


class MediaToday(BaseModel):
    count: int = 0
    sources: int = 0
    bullish: int = 0
    neutral: int = 0
    bearish: int = 0
    unclassified: int = 0
    window_hours: int = WINDOW_HOURS
    window_start: datetime | None = None


class MediaWindow(BaseModel):
    days: int = 7
    count: int = 0
    sources: int = 0
    bullish: int = 0
    neutral: int = 0
    bearish: int = 0
    unclassified: int = 0


class MediaAttention(BaseModel):
    z: float | None = None
    baseline_mean: float | None = None
    baseline_days: int = 0
    level: AttentionLevel = "unknown"
    baseline_kind: BaselineKind | None = None


class MediaTone(BaseModel):
    balance: float | None = None
    label: ToneLabel | None = None
    sample: int = 0


class MediaHeadline(BaseModel):
    id: str
    title: str
    source: str
    published_at: datetime
    label: Label | None = None
    url: str


class MediaHistoryPoint(BaseModel):
    date: date
    count: int = 0
    bullish: int = 0
    neutral: int = 0
    bearish: int = 0


class StockMedia(BaseModel):
    symbol: str
    as_of: date
    data_through: datetime | None = None
    today: MediaToday = Field(default_factory=MediaToday)
    window: MediaWindow = Field(default_factory=MediaWindow)
    attention: MediaAttention = Field(default_factory=MediaAttention)
    tone: MediaTone = Field(default_factory=MediaTone)
    headlines: list[MediaHeadline] = Field(default_factory=list)
    history: list[MediaHistoryPoint] = Field(default_factory=list)
    coverage: Coverage = "none"
    notice: str | None = None


class MarketMediaRow(BaseModel):
    symbol: str
    name: str | None = None
    count: int = 0
    sources: int = 0
    z: float | None = None
    level: AttentionLevel = "unknown"
    balance: float | None = None
    label: ToneLabel | None = None
    sample: int = 0


class FeedHealth(BaseModel):
    source: str
    last_fetched_at: datetime | None = None
    items_24h: int = 0
    ok: bool = False
    # Consecutive failed/refused polls and when the next attempt is allowed (escalating
    # backoff, capped at a day); 0 / null while the feed is healthy.
    error_streak: int = 0
    retry_after: datetime | None = None


class MarketMedia(BaseModel):
    as_of: date
    data_through: datetime | None = None
    # The window ``most_covered`` counts over (see ``WINDOW_HOURS``).
    window_hours: int = WINDOW_HOURS
    window_start: datetime | None = None
    most_covered: list[MarketMediaRow] = Field(default_factory=list)
    most_bullish: list[MarketMediaRow] = Field(default_factory=list)
    most_bearish: list[MarketMediaRow] = Field(default_factory=list)
    feeds: list[FeedHealth] = Field(default_factory=list)
    notice: str | None = None
