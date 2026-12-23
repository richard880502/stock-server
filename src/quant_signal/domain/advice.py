"""AI advice records and their after-the-fact outcomes (the "AI 成績單").

Every AI guide, bull/bear debate and paper-trade proposal is stored with what the model was
shown and what it concluded. A daily job later measures what the stock actually did over the
next 5, 20 and 60 sessions. Nothing here feeds back into the quant signal.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

AdviceKind = Literal["guide", "debate", "proposal"]
AdviceChannel = Literal["web", "mcp"]
AdviceStance = Literal["bullish", "neutral", "cautious", "bearish"]
FirstHit = Literal["stop", "target", "both"]

ADVICE_KINDS: tuple[str, ...] = ("guide", "debate", "proposal")
# Sessions after the advice date at which an outcome is measured.
HORIZONS: tuple[int, ...] = (5, 20, 60)
# 60 sessions is about 90 calendar days: a record still open this many days after its
# ``as_of`` can never resolve, so the job stops measuring it and the scorecard excludes it.
ABANDON_AFTER_DAYS = 200
# The scorecard gives a rate or an average only from this many samples; below it, counts only.
MIN_RATE_SAMPLES = 30

HEADLINE_LIMIT = 300
TEXT_LIMIT = 8000


def stance_direction(stance: str | None) -> int | None:
    """+1 expects the stock to rise, -1 to fall, 0 takes no side, None when unknown.

    ``cautious`` counts as -1: the advice was to stay out or cut exposure.
    """
    if stance == "bullish":
        return 1
    if stance in ("bearish", "cautious"):
        return -1
    if stance == "neutral":
        return 0
    return None


def signal_direction(action: str | None) -> int | None:
    """The quant signal's view on the same scale: increase +1, reduce/avoid -1, hold 0."""
    if action == "increase":
        return 1
    if action in ("reduce", "avoid"):
        return -1
    if action == "hold":
        return 0
    return None


def proposal_stance(action: str) -> AdviceStance:
    """A proposal's buy/sell/hold on the stance scale."""
    return {"buy": "bullish", "sell": "bearish"}.get(action, "neutral")  # type: ignore[return-value]


class AdviceRecord(BaseModel):
    """One piece of AI advice as it was given. Never rewritten, except ``reference_close``."""

    id: UUID
    user_id: UUID | None = None  # who asked; never returned by the API
    kind: AdviceKind
    channel: AdviceChannel = "web"
    symbol: str
    name: str = ""
    as_of: date  # the data date the advice was based on
    created_at: datetime
    model: str
    judge_model: str | None = None
    prompt_version: str
    stance: AdviceStance | None = None  # None: the text carried no readable stance
    headline: str = Field(default="", max_length=HEADLINE_LIMIT)
    text: str = Field(default="", max_length=TEXT_LIMIT)  # the guide / rationale shown
    entry_price: float | None = None  # proposals only
    stop_loss: float | None = None
    take_profit: float | None = None
    horizon_days: int | None = None
    confidence: str | None = None
    # The deterministic quant signal the model was shown, kept as the baseline.
    signal_action: str | None = None
    signal_score: float | None = None
    regime: str | None = None  # market state: risk_on | neutral | risk_off
    data_sufficient: bool = True
    # Asked for a past date (two or more sessions already existed after ``as_of``): the model
    # may have seen the answer, so the scorecard leaves it out.
    backdated: bool = False
    source_id: UUID | None = None  # the paper proposal this record mirrors
    reference_close: float | None = None  # official close on the entry session
    evidence: dict[str, Any] | None = None  # the trimmed payload the model was shown
    evidence_bytes: int = 0


class AdviceOutcome(BaseModel):
    """What the stock did over ``horizon`` sessions after the advice date.

    Returns are in percent. ``return_pct`` adds back cash dividends that went ex inside the
    window. A row with ``final=False`` is a running figure and is replaced on later runs.
    """

    model_config = ConfigDict(frozen=True)

    advice_id: UUID
    horizon: int
    final: bool
    sessions: int  # sessions observed so far; equals ``horizon`` once final
    entry_date: date  # the last session at or before the advice date
    entry_close: float
    last_date: date
    last_close: float
    return_pct: float
    benchmark_return_pct: float | None = None  # TAIEX over the same sessions
    excess_pct: float | None = None  # return_pct - benchmark_return_pct
    max_gain_pct: float  # highest high against the entry close (>= 0 when it ever rose)
    max_drawdown_pct: float  # lowest low against the entry close (<= 0 when it ever fell)
    hit_stop: bool | None = None  # None: the advice gave no stop
    hit_target: bool | None = None  # None: the advice gave no target
    first_hit: FirstHit | None = None  # "both": same session, order unknown
    hit_date: date | None = None
    # A stock dividend or capital increase went ex inside the window: prices are not
    # comparable, so the scorecard leaves this outcome out.
    corporate_action: bool = False
    evaluated_at: datetime


class ReviewGroup(BaseModel):
    """Scorecard figures for one slice of advice. Rates are 0-1; averages are percent.

    A rate or average is None when fewer than ``MIN_RATE_SAMPLES`` samples stand behind it.
    """

    key: str
    count: int  # outcomes in the slice
    directional: int  # those whose advice took a side (+1 or -1)
    hits: int  # directional outcomes where the stock moved the advised way
    hit_rate: float | None = None  # hits / directional
    bullish: int = 0  # advice that expected a rise
    bullish_avg_return_pct: float | None = None  # the stock's own return, not signed
    bearish: int = 0  # bearish or cautious advice
    bearish_avg_return_pct: float | None = None  # positive: the stock rose anyway
    directional_excess_count: int = 0  # directional outcomes that have an index return
    # Mean of direction * excess over those: positive when siding with the advice beat the index.
    avg_directional_excess_pct: float | None = None
    # AI against the quant signal, only on the outcomes where both took a side.
    paired: int = 0
    paired_hits: int = 0  # the AI's hits among them
    paired_hit_rate: float | None = None  # paired_hits / paired
    signal_hits: int = 0
    signal_hit_rate: float | None = None  # signal_hits / paired
    with_levels: int = 0  # outcomes whose advice gave a stop or a target
    target_first: int = 0
    stop_first: int = 0  # includes "both"


class ReviewSummary(BaseModel):
    horizon: int
    days: int  # look-back in calendar days
    total_records: int  # every stored record in the look-back
    scored: int  # samples with a final outcome at this horizon
    pending: int  # eligible samples whose window is not complete yet
    excluded: int  # backdated, insufficient data or a corporate action
    min_samples: int = MIN_RATE_SAMPLES
    overall: ReviewGroup
    by_kind: list[ReviewGroup]
    by_prompt_version: list[ReviewGroup]
    by_regime: list[ReviewGroup]
    by_stance: list[ReviewGroup]


class ReviewRecord(BaseModel):
    """A stored record for the list: no evidence, no user."""

    id: UUID
    kind: AdviceKind
    channel: AdviceChannel
    symbol: str
    name: str
    as_of: date
    created_at: datetime
    model: str
    prompt_version: str
    stance: AdviceStance | None
    headline: str
    stop_loss: float | None
    take_profit: float | None
    horizon_days: int | None
    confidence: str | None
    signal_action: str | None
    regime: str | None
    reference_close: float | None
    backdated: bool
    data_sufficient: bool
    outcomes: list[AdviceOutcome] = Field(default_factory=list)


class ReviewRecordDetail(ReviewRecord):
    judge_model: str | None
    entry_price: float | None
    signal_score: float | None
    text: str
    evidence: dict[str, Any] | None


class ReviewRecordPage(BaseModel):
    items: list[ReviewRecord]
    total: int
