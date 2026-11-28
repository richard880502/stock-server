"""ORM rows of the crowd layer (see ``domain/social.py``).

Small-data design: no pre-aggregated daily table. A post row is ~100 bytes and the board
carries well under 200 posts a day, so aggregates are computed at read time from posts and
their observations; that keeps every as-of read exact (``available_at <= cutoff``) with no
second copy to drift. The retention job clears only the title (and the file name used to read
comments), never the row, so aggregates stay reproducible.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class SocialPostRow(Base):
    __tablename__ = "social_posts"

    post_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    board: Mapped[str] = mapped_column(String(24), nullable=False)
    category: Mapped[str] = mapped_column(String(8), nullable=False)
    title: Mapped[str | None] = mapped_column(String(120))
    is_reply: Mapped[bool] = mapped_column(Boolean, nullable=False)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    post_date: Mapped[date] = mapped_column(Date, nullable=False)
    fetch_key: Mapped[str | None] = mapped_column(String(24))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_social_posts_date", "board", "post_date"),
        Index("ix_social_posts_posted", "posted_at"),
    )


class SocialPostSymbolRow(Base):
    __tablename__ = "social_post_symbols"

    post_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("social_posts.post_id", ondelete="CASCADE"), primary_key=True
    )
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)

    __table_args__ = (Index("ix_social_post_symbols_symbol", "symbol"),)


class SocialObservationRow(Base):
    __tablename__ = "social_post_observations"

    post_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("social_posts.post_id", ondelete="CASCADE"), primary_key=True
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    net_pushes: Mapped[int | None] = mapped_column(Integer)
    pushes: Mapped[int | None] = mapped_column(Integer)
    boos: Mapped[int | None] = mapped_column(Integer)
    arrows: Mapped[int | None] = mapped_column(Integer)


class SocialRunRow(Base):
    __tablename__ = "social_runs"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    slot: Mapped[str] = mapped_column(String(20), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    pages: Mapped[int] = mapped_column(Integer, nullable=False)
    new_posts: Mapped[int] = mapped_column(Integer, nullable=False)
    matched: Mapped[int] = mapped_column(Integer, nullable=False)
    requests: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked: Mapped[bool] = mapped_column(Boolean, nullable=False)
    note: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (Index("ix_social_runs_finished", "source", "finished_at"),)


class SocialStateRow(Base):
    __tablename__ = "social_state"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
