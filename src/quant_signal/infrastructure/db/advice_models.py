"""ORM rows of the AI advice review (see ``domain/advice.py``)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class AdviceRow(Base):
    __tablename__ = "ai_advice"
    __table_args__ = (
        Index("ix_ai_advice_as_of", "as_of"),
        Index("ix_ai_advice_symbol_as_of", "symbol", "as_of"),
        Index("ix_ai_advice_kind_created", "kind", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    judge_model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(48), nullable=False)
    stance: Mapped[str | None] = mapped_column(String(12))
    headline: Mapped[str] = mapped_column(String(300), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    entry_price: Mapped[float | None] = mapped_column(Float)
    stop_loss: Mapped[float | None] = mapped_column(Float)
    take_profit: Mapped[float | None] = mapped_column(Float)
    horizon_days: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[str | None] = mapped_column(String(16))
    signal_action: Mapped[str | None] = mapped_column(String(16))
    signal_score: Mapped[float | None] = mapped_column(Float)
    regime: Mapped[str | None] = mapped_column(String(16))
    data_sufficient: Mapped[bool] = mapped_column(Boolean, nullable=False)
    backdated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # No foreign key: a proposal is deleted with its account, the advice must stay.
    source_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    reference_close: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    evidence_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sql_text("0")
    )


class AdviceOutcomeRow(Base):
    __tablename__ = "ai_advice_outcomes"

    advice_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("ai_advice.id", ondelete="CASCADE"), primary_key=True
    )
    horizon: Mapped[int] = mapped_column(Integer, primary_key=True)
    final: Mapped[bool] = mapped_column(Boolean, nullable=False)
    sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    entry_close: Mapped[float] = mapped_column(Float, nullable=False)
    last_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_close: Mapped[float] = mapped_column(Float, nullable=False)
    return_pct: Mapped[float] = mapped_column(Float, nullable=False)
    benchmark_return_pct: Mapped[float | None] = mapped_column(Float)
    excess_pct: Mapped[float | None] = mapped_column(Float)
    max_gain_pct: Mapped[float] = mapped_column(Float, nullable=False)
    max_drawdown_pct: Mapped[float] = mapped_column(Float, nullable=False)
    hit_stop: Mapped[bool | None] = mapped_column(Boolean)
    hit_target: Mapped[bool | None] = mapped_column(Boolean)
    first_hit: Mapped[str | None] = mapped_column(String(8))
    hit_date: Mapped[date | None] = mapped_column(Date)
    corporate_action: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
