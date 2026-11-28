"""ORM rows of the media layer (see ``domain/media.py``).

``news_feed_items`` holds whole-feed headlines filed under every matched listed symbol (no
``instruments`` row needed, unlike ``news_items``); ``news_daily`` is the append-only
revision history of per-symbol daily aggregates; ``news_feed_state`` is the poll
bookkeeping (ETag, backoff, daily request count) that survives restarts.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class NewsFeedItemRow(Base):
    __tablename__ = "news_feed_items"
    __table_args__ = (
        UniqueConstraint("symbol", "url", "source", name="uq_news_feed_item"),
        Index("ix_news_feed_items_symbol_published", "symbol", "published_at"),
        Index("ix_news_feed_items_hash", "headline_hash"),
        Index("ix_news_feed_items_available", "available_at"),
        # the classifier backlog and today's classified count are read every minute
        Index(
            "ix_news_feed_items_unlabelled",
            "published_at",
            postgresql_where=text("sentiment_label IS NULL"),
        ),
        Index(
            "ix_news_feed_items_classified",
            "classified_at",
            postgresql_where=text("classified_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    headline: Mapped[str] = mapped_column(String(120), nullable=False)
    headline_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sentiment_label: Mapped[str | None] = mapped_column(String(16))
    sentiment_score: Mapped[float | None] = mapped_column(Float)
    # When this system first held the row; every as-of read filters on it.
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    classified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Missing/invalid model answers for this headline; at 3 the backlog query skips the row.
    classify_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )


class NewsDailyRow(Base):
    __tablename__ = "news_daily"
    __table_args__ = (Index("ix_news_daily_day_available", "day", "available_at"),)

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    bullish: Mapped[int] = mapped_column(Integer, nullable=False)
    neutral: Mapped[int] = mapped_column(Integer, nullable=False)
    bearish: Mapped[int] = mapped_column(Integer, nullable=False)
    unclassified: Mapped[int] = mapped_column(Integer, nullable=False)
    sources: Mapped[int] = mapped_column(Integer, nullable=False)
    source_keys: Mapped[str] = mapped_column(Text, nullable=False, default="")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NewsFeedStateRow(Base):
    __tablename__ = "news_feed_state"

    url: Mapped[str] = mapped_column(String(300), primary_key=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_http: Mapped[int | None] = mapped_column(Integer)
    last_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    etag: Mapped[str | None] = mapped_column(String(200))
    last_modified: Mapped[str | None] = mapped_column(String(64))
    requests_day: Mapped[date | None] = mapped_column(Date)
    requests_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_streak: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
