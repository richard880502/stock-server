"""Domain models of the regulator notices (主管機關公告): stored rows and the read-API shapes.

Display and counting only. These rows are kept apart from the media headlines on purpose:
they are never classified, never counted as media attention and never placed in an AI
prompt (see ``application/regulator_feeds.py``).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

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
FSC_DOMAIN = "fsc.gov.tw"


def host_is_fsc(host: str | None) -> bool:
    """``fsc.gov.tw`` or any subdomain of it."""
    host = (host or "").lower().rstrip(".")
    return host == FSC_DOMAIN or host.endswith(f".{FSC_DOMAIN}")


def url_is_fsc(url: str) -> bool:
    """An ``http(s)`` URL on an FSC host: the only links a notice may carry."""
    try:
        parts = urlsplit(url.strip())
        return parts.scheme in ("http", "https") and host_is_fsc(parts.hostname)
    except ValueError:
        return False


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
    # Listed companies the title names as the penalised party, decided once, when the notice
    # was first stored, against the names known then. ``symbols_matched_at`` is that moment (or
    # the moment of the last explicit re-match); a link is never visible before it.
    symbols: list[str] = Field(default_factory=list)
    symbols_matched_at: datetime | None = None

    @model_validator(mode="after")
    def _matched_when_first_seen(self) -> RegulatorNotice:
        if self.symbols_matched_at is None:
            self.symbols_matched_at = self.first_seen_at
        return self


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
