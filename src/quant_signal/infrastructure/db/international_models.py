"""ORM row for the international linkage data (see ``domain/international.py``).

One tidy long table ``(series, trade_date)`` instead of a table per source: every series is
a daily close with the same provenance, new series need no migration, and the read path is
a single query. Published rows are final (``ON CONFLICT DO NOTHING``).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Date, DateTime, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class InternationalDailyRow(Base):
    __tablename__ = "international_daily"

    series: Mapped[str] = mapped_column(String(16), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    close: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    open: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    high: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    low: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    reference_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    contract: Mapped[str | None] = mapped_column(String(16))
    volume: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_international_daily_available", "series", "available_at"),)
