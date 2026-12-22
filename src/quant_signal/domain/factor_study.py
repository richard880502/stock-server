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
    up_market_dates: int = 0  # sample dates where the universe's own mean return was > 0
    excess_up_market_pct: float | None = None
    down_market_dates: int = 0  # ... was <= 0
    excess_down_market_pct: float | None = None
    raw_down_market_pct: float | None = None  # the list's own mean return on those dates
    # Set when the preset's rules were chosen after looking at the history up to that day:
    # everything up to it is in-sample. The two figures below count only the dates after it.
    designed_on: date | None = None
    after_design_dates: int = 0
    excess_after_design_pct: float | None = None
    # How far the list had already risen when it was chosen: the mean over the sample dates of
    # the picks' median return over the 20 / 60 sessions before the pick, percent.
    entry_ret_20d_pct: float | None = None
    entry_ret_60d_pct: float | None = None


class SizeRecord(BaseModel):
    """One preset's list cut at a larger size than the main record's, at one horizon: whether
    the result of the top 20 holds for a longer list (a short list is easily moved by a few
    stocks). ``avg_count`` is the stocks really listed; a preset with fewer matches than
    ``top_n`` lists them all."""

    key: str
    top_n: int
    horizon: int
    dates: int
    avg_count: float
    excess_pct: float
    win_share: float
    excess_early_pct: float | None
    excess_late_pct: float | None


class CurvePoint(BaseModel):
    day: date
    equity: float
    benchmark: float


class StudyCurve(BaseModel):
    """One preset's list really held: bought, rebalanced every ``hold_sessions``, costs paid.

    ``equity`` and ``benchmark`` both start at 1 on the first session held. The benchmark is
    the whole universe of the day held the same way (equal weights, same rebalance days) with
    no costs. ``points`` keeps one session in every few (and the last); the drawdowns and
    returns are measured on every session.
    """

    key: str
    hold_sessions: int
    top_n: int
    rebalances: int
    points: list[CurvePoint]
    total_return_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    max_drawdown_pct: float
    benchmark_max_drawdown_pct: float
    avg_turnover: float
    cost_paid_pct: float
    periods: int
    period_win_share: float | None
    # The excess return when the first purchase is made one, two, ... sample dates later
    # (same rules, other weeks): how much of the result is the luck of the starting week.
    start_excess_pct: list[float] = []


class BenchmarkDay(BaseModel):
    """What "just holding the market" earned from one sample date, %, keyed by horizon."""

    day: date
    # Every stock of the date weighted by market value; empty while share counts are unknown.
    cap_weighted_pct: dict[str, float] = {}
    etf_0050_pct: dict[str, float] = {}  # empty where the ETF's history is not stored


class BenchmarkRecord(BaseModel):
    """One benchmark at one horizon, averaged over the sample dates it is known on."""

    key: str  # "cap_weighted" or "etf_0050"
    horizon: int
    dates: int
    return_pct: float
    universe_return_pct: float  # the liquid universe (equal weights) on the same dates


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
    curves: list[StudyCurve] = []
    # Per metric and score key, the first sample date on which enough stocks have a value
    # (``quant/panel_history``); a key that is absent has no usable history. None for a report
    # computed before this was recorded.
    history: dict[str, date] | None = None
    # Per slowly backfilled input feed (its fetch-coverage dataset), the days that had rows
    # when the run started; the study runs again once a feed has grown well past this. None
    # for a report computed before this was recorded.
    inputs: dict[str, int] | None = None
    # The same "already risen" figure as ``SelectionRecord.entry_ret_*`` for the whole liquid
    # universe, keyed by "20" and "60".
    universe_entry_ret_pct: dict[str, float] | None = None
    # The presets' lists at the larger sizes of ``application.factor_study.WIDER_SIZES``.
    preset_sizes: list[SizeRecord] = []
    # A fingerprint of the presets' rules the lists were made with (``study_rules``); the study
    # runs again when the rules have changed. None for a report computed before this.
    rules: str | None = None
    # The snapshot definition the report was computed with (``snapshot_definition``).
    definition: str | None = None
    # Sample dates whose stored snapshot was kept although its inputs have grown since,
    # because data was still being fetched; a later, quiet run builds them again.
    stale_dates: int = 0
    benchmarks: list[BenchmarkDay] = []  # per sample date
    benchmark_summary: list[BenchmarkRecord] = []
