"""The public summary of the 規則追蹤帳戶 (``GET /api/v1/playbook/paper``). The TypeScript
twin is ``frontend/lib/api/playbook-paper.ts``; money is integer NT$, percentages are percent."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel

from quant_signal.domain.paper import FollowMode


class PlaybookPaperAccount(BaseModel):
    id: UUID
    name: str
    mode: FollowMode
    label: str
    started_at: date  # Taipei date
    equity: int
    cash: int
    cash_pct: float  # of equity
    total_return_pct: float
    benchmark_return_pct: float | None  # TAIEX since ``started_at``; None when unknown
    positions: int
    working_orders: int
    last_fill_at: datetime | None
    buys_filled: int  # filled orders; a board-lot and an odd-lot one count as two
    sells_filled: int
    skipped: dict[str, int]  # reason code -> signals not bought for it


class PlaybookPaper(BaseModel):
    enabled: bool
    slot_pct: float
    initial_cash: int
    accounts: list[PlaybookPaperAccount]
    notes: list[str]
