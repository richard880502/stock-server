"""ORM row of the regulator notices (see ``domain/regulator.py``)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class RegulatorNoticeRow(Base):
    __tablename__ = "regulator_notices"
    __table_args__ = (
        UniqueConstraint("source", "kind", "external_id", name="uq_regulator_notice"),
        Index("ix_regulator_notices_kind_published", "kind", "published_on"),
        Index("ix_regulator_notices_published", "published_on"),
        Index("ix_regulator_notices_first_seen", "first_seen_at"),
        Index("ix_regulator_notices_symbols", "symbols", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    # The feed only gives a calendar date.
    published_on: Mapped[date] = mapped_column(Date, nullable=False)
    # When this system first held the row; every as-of read filters on it.
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    symbols: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'")
    )
    # When ``symbols`` was decided: the first sighting, or the last explicit re-match.
    symbols_matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
