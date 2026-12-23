"""The strategy lab (策略實驗室): an AI-proposed screening strategy and its deterministic backtest.

A run is one attempt: what the user asked for, what the model proposed, whether the proposal
passed the validator (``quant/strategy_spec``), and, when it did, what the fixed backtest
measured and the fixed-rule verdict on it. The model only ever writes the rules; every number
and every verdict line comes from deterministic code.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from quant_signal.domain.factor_study import StudyCurve

# rejected: the proposal failed validation (``errors`` says why); nothing was run.
# queued / running: accepted, waiting for or inside the backtest worker.
# done: ``result`` and ``verdict`` are set.  failed: the backtest could not run (``error``).
StrategyStatus = Literal["rejected", "queued", "running", "done", "failed"]
StrategySource = Literal["ai", "manual"]
VerdictLevel = Literal["pass", "weak", "fail", "insufficient"]


class StrategyFilterOut(BaseModel):
    key: str
    label: str  # the metric's display name
    unit: str = ""
    min: float | None = None
    max: float | None = None
    equals: bool | None = None


class DefensiveRuleOut(BaseModel):
    """The list held while the market filter is off, in display form."""

    filters: list[StrategyFilterOut]
    sort: str
    sort_label: str
    order: Literal["desc", "asc"]
    top_n: int
    universe: Literal["all", "tech", "non_tech"] = "all"


class MarketFilterOut(BaseModel):
    kind: Literal["index_above_ma"]
    window: int
    confirm: int
    otherwise: DefensiveRuleOut | None = None  # None: cash


class StrategySpecOut(BaseModel):
    """A validated strategy in display form (labels resolved)."""

    name: str
    filters: list[StrategyFilterOut]
    sort: str
    sort_label: str
    order: Literal["desc", "asc"]
    top_n: int
    hold_sessions: int
    rationale: str
    fingerprint: str  # sha256 of the rules only
    universe: Literal["all", "tech", "non_tech"] = "all"
    industries: list[str] = []  # official industry names the list is limited to; empty: any
    market_filter: MarketFilterOut | None = None


class StrategyHorizon(BaseModel):
    """The list measured over every sample date, for one forward horizon (sessions)."""

    horizon: int
    dates: int
    avg_count: float
    raw_return_pct: float  # the list's own mean forward return
    excess_pct: float  # mean excess over the liquid universe of the same date
    median_excess_pct: float
    win_share: float  # share of dates the list beat the universe
    excess_early_pct: float | None  # the earlier part of the sample
    excess_late_pct: float | None  # the later part
    worst_excess_pct: float
    down_market_dates: int = 0
    excess_down_market_pct: float | None = None
    raw_down_market_pct: float | None = None


class StrategyPick(BaseModel):
    symbol: str
    name: str


class StrategyLimit(BaseModel):
    """A metric of the strategy that only exists from ``first_day`` on, so the test starts there."""

    key: str
    label: str
    first_day: date


class MarketPhase(BaseModel):
    """One rising or falling stretch of the market inside the backtest window."""

    direction: Literal["up", "down"]
    start: date
    end: date
    market_return_pct: float
    strategy_return_pct: float  # the held list (costs paid, cash periods included)
    excess_pct: float  # strategy minus market, percentage points
    # The lowest and highest strategy return among the starting weeks (the figure above is
    # their average). None for runs stored before every starting week was averaged.
    strategy_min_pct: float | None = None
    strategy_max_pct: float | None = None


class MarketTiming(BaseModel):
    """What the market filter did to the held list."""

    latest_invested: bool  # whether the rule holds stocks on the newest sample date
    # Averages over the starting weeks, the filter being read on every sample date.
    exits: float | None = None  # times the list was sold because the market turned
    reentries: float | None = None  # times it was bought back
    cash_share: float | None = None  # share of the sessions held in cash
    # Only on runs stored when the filter was read on rebalance dates alone.
    periods: int | None = None
    cash_periods: int | None = None


class OffsetResult(BaseModel):
    """The strategy started ``offset`` sample dates (weeks) later, over the common sessions."""

    offset: int
    first_trade: date
    total_return_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    max_drawdown_pct: float
    exits: int = 0
    reentries: int = 0
    cash_share: float = 0.0


class StrategyResult(BaseModel):
    """What the deterministic backtest measured. Percent values are percent, not fractions."""

    panel_version: str  # the screener snapshot version the stored history was built with
    as_of: date  # the newest sample date
    first_day: date
    last_day: date
    sample_dates: int  # sample dates the strategy was tested on (``first_day`` to ``last_day``)
    # Sample dates in the whole stored history. More than ``sample_dates`` when a metric of the
    # strategy starts later than the history does; ``limited_by`` then names those metrics.
    history_dates: int | None = None
    limited_by: list[StrategyLimit] = Field(default_factory=list)
    dates_with_picks: int  # of those, dates on which the rules listed at least MIN_PICKS stocks
    avg_picks: float  # mean list size over all sample dates (0 counts)
    horizons: list[StrategyHorizon]
    # The list really held (equal weight, rebalanced every ``hold_sessions``, costs paid) against
    # the liquid universe held the same way. None when too few holding periods exist.
    curve: StudyCurve | None
    latest_picks: list[StrategyPick]  # the list on the newest sample date
    notes: list[str] = Field(default_factory=list)
    # Empty and None for runs stored before these existed.
    phases: list[MarketPhase] = Field(default_factory=list)
    market_weighting: Literal["cap", "equal"] | None = None  # how the market series is weighted
    # None when the strategy has no market filter, or when there is no curve.
    market_timing: MarketTiming | None = None
    # ``MARKET_RULE_VERSION`` the filter was read with. None without a filter, and on runs
    # stored before it was recorded (the old rule).
    market_rule_version: int | None = None
    # Every starting week on its own; ``curve`` and ``phases`` are their average. Empty for
    # runs stored before this.
    offsets: list[OffsetResult] = Field(default_factory=list)
    # The defensive list on the newest sample date (empty without a defensive rule).
    latest_defensive_picks: list[StrategyPick] = Field(default_factory=list)


class VerdictCheck(BaseModel):
    code: str
    ok: bool
    text: str  # one plain sentence stating the number and what it means


class StrategyVerdict(BaseModel):
    level: VerdictLevel
    headline: str
    checks: list[VerdictCheck]
    caveats: list[str]


class StrategyRun(BaseModel):
    id: UUID
    user_id: UUID
    created_at: datetime
    status: StrategyStatus
    source: StrategySource
    goal: str  # what the user typed ("" for a manual spec)
    model: str | None = None  # the model that wrote the proposal
    attempts: int = 0  # model calls made (a failed validation is fed back once)
    proposal: dict[str, Any] | None = None  # the model's last raw proposal, as received
    errors: list[str] = Field(default_factory=list)  # validation problems, when rejected
    spec: StrategySpecOut | None = None
    result: StrategyResult | None = None
    verdict: StrategyVerdict | None = None
    error: str | None = None  # why the backtest could not run, when failed
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # Distinct strategies this user had already tested when this one was created. The more
    # strategies are tried on the same history, the likelier one looks good by chance.
    tried_before: int = 0


class StrategyRunSummary(BaseModel):
    """One row of the history list (no curve, no raw proposal)."""

    id: UUID
    created_at: datetime
    status: StrategyStatus
    source: StrategySource
    goal: str
    name: str | None = None
    level: VerdictLevel | None = None
    headline: str | None = None
    excess_return_pct: float | None = None
    total_return_pct: float | None = None


class StrategyRunList(BaseModel):
    items: list[StrategyRunSummary]
    total: int


class LabMetric(BaseModel):
    key: str
    label: str
    group: str
    unit: str
    kind: Literal["number", "bool", "score"]
    description: str
    # The first sample date the metric has data on and how many sample dates that leaves.
    # ``history_dates`` 0: no usable history yet. Both None: not recorded for this history.
    history_from: date | None = None
    history_dates: int | None = None


class LabPanel(BaseModel):
    """The stored history a backtest reads. ``available`` is False until the factor study has
    stored its sample dates for the current screener version; nothing can be tested before."""

    available: bool
    version: str
    as_of: date | None = None
    first_day: date | None = None
    sample_dates: int = 0


class LabMeta(BaseModel):
    llm_enabled: bool
    panel: LabPanel
    metrics: list[LabMetric]
    hold_choices: list[int]
    # Per holding length (as text), the fewest sample dates a strategy's metrics must cover.
    min_history_dates: dict[str, int] = Field(default_factory=dict)
    top_min: int
    top_max: int
    max_filters: int
    max_goal: int
    notes: list[str]


class ProposalRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=300)


class ManualRunRequest(BaseModel):
    spec: dict[str, Any]
