"""ORM rows of the strategy lab: the stored screener history and the strategy runs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Date, DateTime, Index, Integer, LargeBinary, String, Text, desc
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from quant_signal.infrastructure.db.models import Base


class ScreenerPanelDayRow(Base):
    """One sample date's whole-market snapshot (``quant/strategy_panel.encode_day``)."""

    __tablename__ = "screener_panel_days"

    batch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    trading_date: Mapped[date] = mapped_column(Date, primary_key=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # What the snapshot was built by and from (``application/factor_study_inputs``), so a
    # later study run can keep it. Null for rows stored before this: they are built again.
    definition: Mapped[str | None] = mapped_column(String(16))
    inputs: Mapped[str | None] = mapped_column(String(32))


class StrategyRunRow(Base):
    __tablename__ = "strategy_runs"
    __table_args__ = (
        Index("ix_strategy_runs_user_created", "user_id", desc("created_at")),
        Index("ix_strategy_runs_fingerprint", "fingerprint"),
        Index("ix_strategy_runs_status_created", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    proposal: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    errors: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    panel_batch: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verdict: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tried_before: Mapped[int] = mapped_column(Integer, nullable=False)
    # How many times the worker put a stuck run back in the queue (internal, never served).
    requeues: Mapped[int] = mapped_column(Integer, nullable=False)
