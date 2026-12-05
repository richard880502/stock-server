"""The screener factor study: how every metric, score and preset did in the past.

A report is built by a slow batch job from the stored history (see
``application/factor_study.py``), stored whole and only read by the API. Nothing here feeds back
into the screener. Percentages are in percent units, shares are 0..1 fractions.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class StudyParams(BaseModel):
    step: int
    lag: int
    horizons: list[int]
    buckets: int
    min_turnover: float
    top_n: int
    cost_pct: float
    early_share: float
    first_day: date
    last_day: date
    split_day: date
    sample_dates: int


class MetricRecord(BaseModel):
    """One metric (or score) at one horizon; the fields of ``quant.factor_study.MetricSummary``."""

    kind: Literal["metric", "score"]  # "score" for the family scores and the composite
    key: str
    horizon: int
    dates: int
    names: int
    first_day: date
    last_day: date
    ic_mean: float
    ic_ir: float | None
    ic_t: float | None
    ic_positive_share: float
    ic_early: float | None
    ic_late: float | None
    bucket_excess_pct: list[float]
    spread_pct: float
    top_excess_early_pct: float | None
    top_excess_late_pct: float | None


class SelectionRecord(BaseModel):
    """One preset's list at one horizon; the fields of ``quant.factor_study.SelectionSummary``."""

    key: str
    horizon: int
    dates: int
    avg_count: float
    first_day: date
    last_day: date
    excess_pct: float
    median_excess_pct: float
    win_share: float
    hit_share: float
    excess_early_pct: float | None
    excess_late_pct: float | None
    worst_excess_pct: float
    raw_return_pct: float
    independent_dates: int
    independent_net_excess_pct: float | None
    independent_win_share: float | None


class FactorStudyReport(BaseModel):
    id: UUID
    version: str  # the screener version the scores come from
    as_of: date  # the newest sample date
    computed_at: datetime
    params: StudyParams
    universe_names: int  # median universe size per sample date (horizon 20)
    universe_return_pct: dict[str, float]  # horizon -> mean forward return of the universe, %
    metrics: list[MetricRecord]
    presets: list[SelectionRecord]
