"""進出場建議 (playbook): the contract shared by the rule engine, storage, API and dashboard.

Percentages are percent (5.0 = 5%). Every number is computed by code; a model may only refer to
facts by id. Rules are data (``rulebooks/*.json``), so no rule parameter appears in the response
types: the text a user reads comes from the backend. The TypeScript twins of the response types
are in ``frontend/lib/api/playbook.ts`` with the same field names (a test compares them).

Storage records (``PlaybookDay``, ``PlaybookTradeRecord``, ``PlaybookStats``, ``Holding``,
``PlaybookDebateRecord``) live here too; ``application/playbook_ports.py`` says how they are kept.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

DISCLAIMER = "歷史統計，不是投資建議；過去的結果不代表未來。本站不會替你下單。"
# Part of the key of stored statistics: bump it when the way they are computed changes.
STATS_VERSION = 1

RulebookStatus = Literal["active", "shadow", "retired"]
PlaybookStatus = Literal["enter", "wait", "avoid", "not_listed", "insufficient"]
HoldingState = Literal["hold", "watch", "exit"]
OddsState = Literal["ready", "computing", "insufficient", "unavailable"]
OddsGrade = Literal["enough", "weak", "poor"]
FactGrade = Literal["tested_useful", "tested_useless", "risk_only", "untested"]
# "pass": the sentence in ``required_text`` holds. For an exit condition that means the exit
# is triggered. "unknown": an input is missing (never treated as a pass).
ConditionStatus = Literal["pass", "fail", "unknown"]
# live: entries the site called 可進場. blocked: listed stocks kept out by the market rule,
# simulated as if bought anyway. shadow: trades of a rulebook on trial.
Book = Literal["live", "blocked", "shadow"]
TradeState = Literal["pending", "open", "closed", "unfilled", "void"]
MarketCode = Literal["TW", "TWO"]


# --------------------------------------------------------------------------- the rulebook


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuarterLineMarket(_Rule):
    kind: Literal["quarter_line"]
    index: MarketCode = "TW"
    window: int = Field(ge=2, le=250)
    confirm: int = Field(ge=1, le=20)


class TwoLinesMarket(_Rule):
    """Two moving averages, each with its own state; ``levels[n]`` is the share held while
    the index is above ``n`` of them."""

    kind: Literal["two_lines"]
    index: MarketCode = "TW"
    windows: list[int] = Field(min_length=2, max_length=2)
    confirm: int = Field(ge=1, le=20)
    levels: list[float] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def _check(self) -> TwoLinesMarket:
        if any(not 2 <= window <= 250 for window in self.windows):
            raise ValueError("windows must be between 2 and 250")
        if any(not 0 <= level <= 1 for level in self.levels) or self.levels != sorted(self.levels):
            raise ValueError("levels must rise from 0 to 1")
        return self


class AlwaysMarket(_Rule):
    kind: Literal["always"]


MarketRule = Annotated[
    QuarterLineMarket | TwoLinesMarket | AlwaysMarket, Field(discriminator="kind")
]


class RulebookSetup(_Rule):
    key: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1)
    preset: str  # a screener preset key; the loader checks it exists
    top_n: int = Field(ge=1, le=200)
    keep_top: int = Field(ge=1, le=500)

    @model_validator(mode="after")
    def _check(self) -> RulebookSetup:
        if self.keep_top < self.top_n:
            raise ValueError("keep_top must not be below top_n")
        return self


class EntryRule(_Rule):
    trigger: Literal["weekly_review", "revenue_day"]
    valid_sessions: int = Field(ge=1, le=60)


class MarketOffExit(_Rule):
    kind: Literal["market_off"]


class RankDropExit(_Rule):
    kind: Literal["rank_drop"]


class TimeStopExit(_Rule):
    kind: Literal["time_stop"]
    sessions: int = Field(ge=1, le=750)
    restart_on_relist: bool = False


class TakeProfitExit(_Rule):
    kind: Literal["take_profit"]
    pct: float = Field(gt=0, le=1000)
    fraction: float = Field(gt=0, le=1)  # 1 sells all; less sells that part, once


class MaBreakExit(_Rule):
    kind: Literal["ma_break"]
    window: int = Field(ge=2, le=250)
    only_when_market_off: bool = False


ExitRule = Annotated[
    MarketOffExit | RankDropExit | TimeStopExit | TakeProfitExit | MaBreakExit,
    Field(discriminator="kind"),
]


class DispositionAvoid(_Rule):
    kind: Literal["disposition"]


class MarginCrowdedWeakAvoid(_Rule):
    kind: Literal["margin_crowded_weak"]
    usage_top_pct: float = Field(gt=0, lt=100)
    ret_60d_bottom_pct: float = Field(gt=0, lt=100)


AvoidRule = Annotated[DispositionAvoid | MarginCrowdedWeakAvoid, Field(discriminator="kind")]


class TradeCost(_Rule):
    buy_pct: float = Field(ge=0, lt=5)
    sell_pct: float = Field(ge=0, lt=5)


class EvidenceGate(_Rule):
    min_trades: int = Field(ge=1)
    min_entry_dates: int = Field(ge=1)


class RulebookRef(BaseModel):
    """What a response says about the rulebook behind it."""

    id: str
    version: int
    label: str
    designed_on: date
    # None until the rules have been live; the service fills in the first recorded date.
    active_since: date | None = None
    stats_checked: bool


class Rulebook(_Rule):
    id: str = Field(pattern=r"^[a-z0-9_]{1,64}$")
    version: int = Field(ge=1)
    status: RulebookStatus
    label: str = Field(min_length=1)
    designed_on: date
    active_since: date | None = None
    stats_checked: bool = False
    min_turnover: float = Field(ge=0)
    market: MarketRule
    setups: list[RulebookSetup] = Field(min_length=1)
    entry: EntryRule
    exits: list[ExitRule] = Field(min_length=1)
    avoid: list[AvoidRule] = Field(default_factory=list)
    cost: TradeCost
    gate: EvidenceGate
    evidence_grades: dict[str, FactGrade] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique(self) -> Rulebook:
        for name, keys in (
            ("setup keys", [setup.key for setup in self.setups]),
            ("exit kinds", [rule.kind for rule in self.exits]),
            ("avoid kinds", [rule.kind for rule in self.avoid]),
        ):
            if len(keys) != len(set(keys)):
                raise ValueError(f"{name} must be unique")
        return self

    def ref(self) -> RulebookRef:
        return RulebookRef(**{name: getattr(self, name) for name in RulebookRef.model_fields})


# --------------------------------------------------------------------------- track records


class OddsSlice(BaseModel):
    """One year, or one half of the period. Win rate, payoff and median come as a group with
    the mean: when the payoff cannot be computed, all three are None and are not shown."""

    model_config = ConfigDict(allow_inf_nan=False)

    label: str  # "2024", "前段", "後段"
    first_day: date
    last_day: date
    trades: int = Field(ge=1)
    expectancy_pct: float
    win_rate_pct: float | None
    payoff: float | None
    median_pct: float | None
    excess_pct: float | None = None

    @model_validator(mode="after")
    def _group(self) -> OddsSlice:
        group = (self.win_rate_pct, self.payoff, self.median_pct)
        if len({value is None for value in group}) != 1:
            raise ValueError("win rate, payoff and median are shown together or not at all")
        return self


class Odds(BaseModel):
    """The record of one setup over history. A rule set with no winning or no losing trade has
    no Odds at all (the field holding it is null)."""

    model_config = ConfigDict(allow_inf_nan=False)

    trades: int = Field(ge=1)
    entry_dates: int = Field(ge=1)
    unfilled: int = Field(ge=0)
    open_trades: int = Field(ge=0)
    # Left out because a price change was beyond the daily limits (not comparable).
    void: int = Field(default=0, ge=0)
    win_rate_pct: float
    avg_win_pct: float
    avg_loss_pct: float  # negative
    payoff: float  # avg_win_pct / |avg_loss_pct|
    breakeven_win_pct: float  # 100 / (1 + payoff)
    expectancy_pct: float
    median_pct: float
    worst_pct: float
    # 5th and 95th percentiles, resampling entry months.
    win_rate_low: float
    win_rate_high: float
    expectancy_low: float
    expectancy_high: float
    # Only one trade in ten closed further than this below its entry price (closes, so an
    # intraday low may be deeper). Zero or negative.
    mae_p90_pct: float
    median_sessions: float
    # Buying every liquid stock on the same dates, and this record minus that.
    baseline_pct: float | None = None
    excess_pct: float | None = None
    by_year: list[OddsSlice] = Field(default_factory=list)
    early: OddsSlice | None = None
    late: OddsSlice | None = None
    after_design_trades: int = Field(ge=0)
    first_day: date
    last_day: date
    designed_on: date


class OddsSet(BaseModel):
    """One setup's statistics: following the rules, and buying while the market rule said no."""

    setup: str
    label: str
    normal: Odds | None = None
    market_ignored: Odds | None = None
    # Grade of ``normal``; None when there is no ``normal``.
    evidence_grade: OddsGrade | None = None


class PlaybookStats(BaseModel):
    """Stored statistics of one rulebook on one factor-study batch."""

    rulebook_id: str
    version: int
    spec_hash: str
    batch: UUID  # FactorStudyReport.id
    stats_version: int = STATS_VERSION
    setups: dict[str, OddsSet]  # by setup key
    computed_at: datetime
    seconds: float


# --------------------------------------------------------------------------- evidence


class Fact(BaseModel):
    """One number (or state) with its source. Screens and models only use ``text``."""

    id: str
    label: str
    value: bool | float | str
    unit: str = ""
    text: str
    as_of: date
    source: str
    grade: FactGrade = "untested"
    in_stats: bool = False  # whether the win rate was computed with it


class MissingFact(BaseModel):
    id: str
    label: str


class Condition(BaseModel):
    key: str
    label: str
    status: ConditionStatus
    actual_text: str
    required_text: str
    needed_text: str = ""  # what is still missing / how far from triggering
    in_stats: bool
    fact_ids: list[str] = Field(default_factory=list)


class Level(BaseModel):
    """A reference price."""

    key: str
    label: str
    price: float
    change_pct: float  # against the latest close
    note: str = ""
    in_rules: bool = False
    # NT$ lost on a NT$100,000 purchase, costs included (only ``typical_deep_dip``).
    loss_per_100k: float | None = None


class Contradiction(BaseModel):
    key: str
    text: str
    fact_ids: list[str] = Field(default_factory=list)


class AvoidReason(BaseModel):
    """An avoid condition that holds."""

    key: str  # the avoid kind
    label: str
    text: str
    fact_ids: list[str] = Field(default_factory=list)


class SetupMatch(BaseModel):
    """A setup of the rulebook that selected the stock."""

    key: str
    label: str
    rank: int  # on the review date
    rank_now: int | None = None  # latest snapshot, for reference only
    evidence_grade: OddsGrade | None = None


class EntryPlan(BaseModel):
    conditions: list[Condition] = Field(default_factory=list)
    when_text: str
    valid_until: date | None = None
    sessions_left: int | None = None


class ExitPlan(BaseModel):
    conditions: list[Condition] = Field(default_factory=list)  # any one triggers
    when_text: str
    next_review_text: str


# --------------------------------------------------------------------------- holdings


class TriggeredExit(BaseModel):
    key: str  # the exit kind
    label: str
    trigger_date: date
    text: str


class HoldingVerdict(BaseModel):
    """What the rules say about a stock the user says they hold."""

    status: HoldingState
    headline: str  # shown beside the word for ``status``, so it does not repeat it
    entry_date: date
    cost_price: float | None = None
    pnl_pct: float | None = None  # against the user's cost only
    return_pct: float | None = None  # adjusted, from the entry day's close (what the rules use)
    conditions: list[Condition] = Field(default_factory=list)
    triggered: list[TriggeredExit] = Field(default_factory=list)
    # False: not listed on the purchase date (or it cannot be told), so rank_drop does not
    # apply and the win rate is not about this purchase.
    rule_bought: bool
    note: str | None = None


class Holding(BaseModel):
    """A stored holding mark."""

    user_id: UUID
    symbol: str
    entry_date: date
    cost_price: float | None = None
    updated_at: datetime


class HoldingInput(BaseModel):
    """PUT /holdings/{symbol}"""

    model_config = ConfigDict(extra="forbid")

    entry_date: date
    cost_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class HoldingItem(BaseModel):
    """PUT /holdings/{symbol} answers one; GET /holdings lists them."""

    symbol: str
    name: str
    entry_date: date
    cost_price: float | None = None
    holding: HoldingVerdict | None = None  # None while it cannot be judged
    disclaimer: str = DISCLAIMER


class HoldingsResponse(BaseModel):
    items: list[HoldingItem]
    disclaimer: str = DISCLAIMER


# --------------------------------------------------------------------------- verdict and today


class PlaybookVerdict(BaseModel):
    """GET /stocks/{symbol}"""

    symbol: str
    name: str
    market: MarketCode
    as_of: date | None = None
    review_date: date | None = None
    data_complete: bool
    data_note: str | None = None
    rulebook: RulebookRef
    setup: SetupMatch | None = None  # the one the advice is about
    also_matches: list[SetupMatch] = Field(default_factory=list)
    status: PlaybookStatus
    headline: str  # shown beside the word for ``status``
    status_reason: str
    entry: EntryPlan
    exits: ExitPlan
    avoid: list[AvoidReason] = Field(default_factory=list)
    levels: list[Level] = Field(default_factory=list)
    contradictions: list[Contradiction] = Field(default_factory=list)
    odds: Odds | None = None
    odds_if_market_ignored: Odds | None = None
    odds_state: OddsState
    evidence_grade: OddsGrade | None = None
    holding: HoldingVerdict | None = None
    facts: list[Fact] = Field(default_factory=list)
    missing: list[MissingFact] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER


class TodayMarket(BaseModel):
    exposure: float = Field(ge=0, le=1)
    state_text: str
    change_text: str
    summary_text: str


class TodayEntry(BaseModel):
    symbol: str
    name: str
    market: MarketCode
    rank: int
    rank_now: int | None = None
    status: PlaybookStatus
    reason_text: str
    is_new: bool
    weeks_on_list: int  # lists in a row with the stock in them (one a week or one a month)
    listed_text: str = ""  # the same in words
    on_both_lists: bool
    close: float | None = None
    change_pct: float | None = None


class TodayList(BaseModel):
    setup: str
    label: str
    odds: Odds | None = None
    odds_state: OddsState
    evidence_grade: OddsGrade | None = None
    entries: list[TodayEntry] = Field(default_factory=list)
    note: str | None = None  # why there is no list (its inputs are missing on the review day)


class DroppedEntry(BaseModel):
    setup: str
    symbol: str
    name: str


class RecordLine(BaseModel):
    closed: int
    wins: int
    losses: int
    open: int
    text: str


class PlaybookToday(BaseModel):
    """GET /today, also the payload of ``PlaybookDay``. Before the first computation
    ``as_of`` is null and ``data_note`` says so."""

    as_of: date | None = None
    review_date: date | None = None
    data_complete: bool
    data_note: str | None = None
    rulebook: RulebookRef | None = None
    market: TodayMarket | None = None
    lists: list[TodayList] = Field(default_factory=list)
    dropped: list[DroppedEntry] = Field(default_factory=list)
    refresh_text: str = ""  # when the lists change
    record_line: RecordLine | None = None
    disclaimer: str = DISCLAIMER


# --------------------------------------------------------------------------- rules and record


class RulebookSetupView(BaseModel):
    key: str
    label: str


class RulebookView(RulebookRef):
    status: RulebookStatus
    setups: list[RulebookSetupView]
    plain_text: list[str]  # from the rule kinds' describe()
    odds_by_setup: dict[str, OddsSet] = Field(default_factory=dict)


class RulesResponse(BaseModel):
    """GET /rules"""

    active_id: str | None = None
    rulebooks: list[RulebookView]
    disclaimer: str = DISCLAIMER


class PlaybookDay(BaseModel):
    """One stored day of one rulebook. ``payload`` is ``PlaybookToday`` as JSON."""

    rulebook_id: str
    version: int
    trading_date: date
    review_date: date | None = None
    data_complete: bool
    payload: dict[str, Any]
    created_at: datetime


class PlaybookTrade(BaseModel):
    """One trade of the public record. ``net_return_pct`` of an open trade is its return so
    far (costs included)."""

    id: UUID
    rulebook_id: str
    version: int
    setup: str
    symbol: str
    name: str
    review_date: date
    book: Book
    state: TradeState
    signal_date: date | None = None
    entry_date: date | None = None
    entry_close: float | None = None
    exit_date: date | None = None
    exit_close: float | None = None
    # An exit kind, or "no_quote" (suspended / delisted).
    exit_reason: str | None = None
    net_return_pct: float | None = None
    baseline_pct: float | None = None
    index_return_pct: float | None = None
    mae_pct: float | None = None
    sessions: int = 0
    note: str | None = None


class PlaybookTradeRecord(PlaybookTrade):
    """A trade as stored. ``rulebook``, ``evidence`` and ``promised_odds`` are what held when
    it was recorded and are never rewritten; ``progress`` is the state ``advance_trade`` needs
    to carry a trade to its next session (owned by ``quant/playbook_replay``, JSON values)."""

    rulebook: dict[str, Any]
    evidence: dict[str, Any] = Field(default_factory=dict)
    promised_odds: dict[str, Any] | None = None
    progress: dict[str, Any] = Field(default_factory=dict)

    def public(self) -> PlaybookTrade:
        return PlaybookTrade(**{name: getattr(self, name) for name in PlaybookTrade.model_fields})


class RecordSummary(BaseModel):
    """The record of one (rulebook version, setup, book). ``live_odds`` stays null until
    enough trades have closed; the counts are always given."""

    rulebook_id: str
    version: int
    setup: str
    setup_label: str
    book: Book
    closed: int
    wins: int
    losses: int
    open: int
    unfilled: int
    void: int
    open_avg_pct: float | None = None
    live_odds: Odds | None = None
    historical_odds: Odds | None = None
    entry_weeks: int
    comparison_text: str | None = None
    warning_text: str | None = None


class RecordResponse(BaseModel):
    """GET /record"""

    summaries: list[RecordSummary]
    trades: list[PlaybookTrade]
    total: int
    disclaimer: str = DISCLAIMER


# --------------------------------------------------------------------------- the debate

ClaimOp = Literal["gt", "lt", "positive", "negative", "is_true", "is_false"]
DebateView = Literal["agree", "caution", "disagree"]
RulingVerdict = Literal["stands", "weak", "rejected"]
DebateStatus = Literal["running", "done", "failed"]
DebateStage = Literal["arguing", "checking", "judging", "done"]


# What the models must return (their text holds ``{{fact_id}}`` placeholders, never numbers).


class ComparisonDraft(_Rule):
    left: str
    op: ClaimOp
    right: str | None = None  # only for gt / lt

    @model_validator(mode="after")
    def _operands(self) -> ComparisonDraft:
        if (self.op in ("gt", "lt")) != (self.right is not None):
            raise ValueError("gt and lt compare two facts; the other operators take one")
        return self


class ClaimDraft(_Rule):
    id: str = Field(min_length=1, max_length=8)
    text: str = Field(min_length=1, max_length=400)
    checks: list[ComparisonDraft] = Field(default_factory=list, max_length=4)
    facts: list[str] = Field(default_factory=list, max_length=8)


class ConcessionDraft(_Rule):
    fact: str
    text: str = Field(min_length=1, max_length=400)


class DebaterOutput(_Rule):
    claims: list[ClaimDraft] = Field(min_length=1, max_length=4)
    strongest: str
    concede: ConcessionDraft


class RulingDraft(_Rule):
    claim: str
    verdict: RulingVerdict
    reason: str = Field(max_length=400)


class WatchItemDraft(_Rule):
    text: str = Field(min_length=1, max_length=400)
    facts: list[str] = Field(default_factory=list, max_length=8)


class JudgeOutput(_Rule):
    view: DebateView
    rulings: list[RulingDraft] = Field(max_length=8)
    strongest_bear: str | None = None
    strongest_bull: str | None = None
    summary: str = Field(min_length=1, max_length=800)
    watch_items: list[WatchItemDraft] = Field(default_factory=list, max_length=3)


# What the API answers, after the program's checks.


class TextPart(BaseModel):
    """A run of text; with ``fact_id`` it is a number the reader can open (see ``facts``)."""

    text: str
    fact_id: str | None = None


class CheckResult(BaseModel):
    left: str
    op: ClaimOp
    right: str | None = None
    holds: bool
    text: str


class DebateClaim(BaseModel):
    id: str
    parts: list[TextPart]
    checks: list[CheckResult] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)
    # "returned": a comparison it quoted does not hold; shown, never sent to the judge.
    status: Literal["accepted", "returned"]
    verdict: RulingVerdict | None = None
    reason: list[TextPart] = Field(default_factory=list)  # the judge's own
    # The best verdict the program allows for what the claim quotes (accepted claims only).
    max_verdict: RulingVerdict | None = None
    ceiling_note: str | None = None  # why the program lowered the judge's verdict


class DebateConcession(BaseModel):
    fact_id: str
    parts: list[TextPart]


class DebateSide(BaseModel):
    claims: list[DebateClaim] = Field(default_factory=list)
    strongest: str | None = None  # a claim id
    concede: DebateConcession | None = None
    note: str | None = None  # e.g. this side produced no claim that passed the checks


class WatchItem(BaseModel):
    parts: list[TextPart]
    fact_ids: list[str] = Field(default_factory=list)


class DebateRule(BaseModel):
    """The rule verdict the debate was about, as it stood then."""

    status: PlaybookStatus
    headline: str
    close: float | None = None
    market_state: str | None = None


class DebateResult(BaseModel):
    """The stored outcome. It never changes the rule verdict."""

    view: DebateView
    summary: list[TextPart]
    bull: DebateSide
    bear: DebateSide
    watch_items: list[WatchItem] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)  # every fact the text refers to
    rule: DebateRule | None = None  # absent on debates stored before prompt v3


class DebatePreview(BaseModel):
    """Both sides' checked claims while the judge is still at work: no claim has a verdict."""

    bull: DebateSide
    bear: DebateSide
    facts: list[Fact] = Field(default_factory=list)  # every fact the text refers to


class PlaybookDebate(BaseModel):
    """GET and POST /stocks/{symbol}/debate"""

    id: UUID
    symbol: str
    as_of: date
    status: DebateStatus
    stage: DebateStage
    model: str
    prompt_version: str
    started_at: datetime
    finished_at: datetime | None = None
    seconds: float | None = None
    error: str | None = None
    result: DebateResult | None = None  # set when done
    preview: DebatePreview | None = None  # only while running, once the sides are checked
    # A finished debate about earlier evidence, or by another prompt version or model.
    outdated: bool = False
    changes: list[str] = Field(default_factory=list)  # only when outdated: what changed since
    disclaimer: str = DISCLAIMER


class PlaybookDebateRecord(BaseModel):
    """A debate as stored; (symbol, as_of, evidence_hash, prompt_version, model) is unique."""

    id: UUID
    symbol: str
    as_of: date
    evidence_hash: str
    prompt_version: str
    model: str
    status: DebateStatus
    stage: DebateStage
    # As JSON: the DebateResult when done, the DebatePreview while judging.
    payload: dict[str, Any] | None = None
    # Of the last attempt; ``earlier`` sums up the attempts on the same key before it.
    tokens: dict[str, Any] | None = None
    seconds: float | None = None
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None

    def public(self) -> PlaybookDebate:
        values = {
            name: getattr(self, name)
            for name in PlaybookDebate.model_fields
            if name in PlaybookDebateRecord.model_fields
        }
        result = preview = None
        if self.payload is not None and self.status == "done":
            result = DebateResult.model_validate(self.payload)
        elif self.payload is not None and self.status == "running":
            preview = DebatePreview.model_validate(self.payload)
        return PlaybookDebate(**values, result=result, preview=preview)


def debate_start_times(
    status: str, error: str | None, started_at: datetime, tokens: dict[str, Any] | None
) -> set[datetime]:
    """When the attempts on one debate row began: a row is claimed again after a failure, and
    its ``tokens`` remember the earlier ones. A claim given back before any model was called
    (``failed`` without an error) is no attempt."""
    tokens = tokens or {}
    known = [tokens.get("started_at"), *(tokens.get("earlier") or {}).get("started", [])]
    found = {datetime.fromisoformat(item) for item in known if item}
    return found if status == "failed" and error is None else found | {started_at}
