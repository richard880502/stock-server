"""Domain models of the regulator notices (主管機關公告): stored rows and the read-API shapes.

Display and counting only. These rows are kept apart from the media headlines on purpose:
they are never classified, never counted as media attention and never placed in an AI
prompt (see ``application/regulator_feeds.py``).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

# One kind per official feed. ``press`` 新聞稿, ``announcement`` 重要公告, ``penalty`` 裁罰案件,
# ``interpretation`` 法令函釋.
Kind = Literal["press", "announcement", "penalty", "interpretation"]
KINDS: tuple[Kind, ...] = ("press", "announcement", "penalty", "interpretation")
KIND_LABELS: dict[str, str] = {
    "press": "新聞稿",
    "announcement": "重要公告",
    "penalty": "裁罰",
    "interpretation": "法令函釋",
}
# ``news_feed_state.source`` of a regulator feed is ``fsc:<kind>``; the media layer ignores
# every state whose source starts with this prefix.
STATE_SOURCE_PREFIX = "fsc:"
SOURCE_FSC = "fsc"
# A title that names more companies than this is not filed under any of them one by one.
MAX_SYMBOLS_PER_NOTICE = 5


class RegulatorNotice(BaseModel):
    """One item of an official feed.

    The feed only carries a calendar date, so ``published_on`` is a date. ``first_seen_at`` is
    when this system first held the item: every as-of read filters on it.
    """

    source: str = Field(default=SOURCE_FSC, max_length=16)
    kind: Kind
    external_id: str = Field(max_length=64)
    title: str
    url: str
    published_on: date
    first_seen_at: datetime
    symbols: list[str] = Field(default_factory=list)


# --- read API -----------------------------------------------------------------------------


class RegulatorNoticeOut(BaseModel):
    id: str
    kind: Kind
    kind_label: str
    title: str
    url: str
    published_on: date
    first_seen_at: datetime
    symbols: list[str] = Field(default_factory=list)


class RegulatorNoticePage(BaseModel):
    as_of: date
    total: int = 0
    limit: int
    offset: int
    items: list[RegulatorNoticeOut] = Field(default_factory=list)
    # Newest ``first_seen_at`` among the rows visible at ``as_of`` / the first one ever.
    data_through: datetime | None = None
    coverage_from: date | None = None
    notice: str | None = None


class RegulatorDay(BaseModel):
    date: date
    press: int = 0
    announcement: int = 0
    penalty: int = 0
    interpretation: int = 0
    total: int = 0


class RegulatorDailyCounts(BaseModel):
    as_of: date
    start: date
    end: date
    days: list[RegulatorDay] = Field(default_factory=list)
    totals: dict[str, int] = Field(default_factory=dict)
    data_through: datetime | None = None
    coverage_from: date | None = None
    notice: str | None = None
