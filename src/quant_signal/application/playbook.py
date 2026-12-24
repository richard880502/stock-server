"""The playbook's daily list, per-stock verdicts and holding checks (DB only; no model, no
network).

``PlaybookService.build_day`` stores one ``PlaybookToday`` per rulebook and trading day once
the day's data is in; ``today`` only reads it. ``for_symbol`` and ``holding_status`` are
computed on request from the same day. List entries and the stock page go through one
``_assess``, so they cannot disagree. Rule parameters and rule text come from the rulebook and
``quant/playbook_rules``. Percentages are percent (5.0 = 5%).

A review day is the last session of its ISO week as far as can be told: a session of a later
week is stored, or the exchange calendar has no other session that week. When a week ends early
without notice (a typhoon), its review day is known only after the next session closes
(``review_known_on``) and nothing is decided from its list before that.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from typing import Any
from uuid import UUID

import numpy as np

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.official_queries import as_of_cutoff
from quant_signal.application.playbook_evidence import (
    FactSheet,
    MarketState,
    add_context_facts,
    add_designed_on_fact,
    add_disposition_facts,
    add_entry_facts,
    add_market_facts,
    add_odds_facts,
    add_price_facts,
    add_rule_facts,
    add_stock_facts,
    contradictions,
    crossed,
    disposition_until,
    disposition_until_text,
    estimated_margin_usage_pct,
    index_moves,
    line_moved_text,
    month_day,
    price_text,
    reference_levels,
    sessions_ahead,
)
from quant_signal.application.ports import QuantRepository
from quant_signal.application.result_cache import ResultCache
from quant_signal.application.screener import (
    PRESET_BY_KEY,
    VERSION,
    select_rows,
    snapshot_value,
)
from quant_signal.application.stocks import StockNotFound, normalize_listed_symbol
from quant_signal.domain.etf import EtfDay, is_etf_symbol
from quant_signal.domain.models import MarketFactorSnapshot, MarketStockDay
from quant_signal.domain.playbook import (
    DISCLAIMER,
    AvoidReason,
    Condition,
    ConditionStatus,
    DroppedEntry,
    EntryPlan,
    ExitPlan,
    ExitRule,
    Holding,
    HoldingItem,
    HoldingsResponse,
    HoldingVerdict,
    MaBreakExit,
    MarginCrowdedWeakAvoid,
    MarketOffExit,
    Odds,
    OddsGrade,
    OddsState,
    PlaybookDay,
    PlaybookStats,
    PlaybookStatus,
    PlaybookToday,
    PlaybookVerdict,
    RankDropExit,
    RecordLine,
    Rulebook,
    RulebookRef,
    RulebookSetup,
    RulebookSetupView,
    RulebookView,
    RulesResponse,
    SetupMatch,
    TakeProfitExit,
    TimeStopExit,
    TodayEntry,
    TodayList,
    TodayMarket,
    TriggeredExit,
)
from quant_signal.domain.tw_trading import price_limit_pct_for
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.market_position import unbroken_tail
from quant_signal.quant.market_timing import market_timing
from quant_signal.quant.paper_calendar import next_trading_day
from quant_signal.quant.price_levels import PriceLevels, PriceRows, price_levels, price_rows
from quant_signal.quant.screener import adjusted_levels, daily_returns

# Sessions of market history read at once (holdings are judged day by day over it).
CALENDAR_SESSIONS = 800
LEVEL_SESSIONS = 90
# How far ahead the next list is looked for (a monthly one is at most weeks away).
NEXT_REVIEW_SESSIONS = 60
# Until this hour of the next day (Taipei) a day with missing data is not published.
DEADLINE_HOUR = 6
MARGIN_COVERAGE = 0.8
# The public record shows no percentage below these, only counts.
RECORD_MIN_CLOSED = 30
RECORD_MIN_ENTRY_WEEKS = 8
# How close to an exit a holding is before it says 留意.
WATCH_RANK_SHARE = 0.8
WATCH_SESSIONS_LEFT = 5
WATCH_TARGET_SHARE = 0.9
WATCH_LINE_PCT = 2.0

FIRST_RUN_NOTE = "第一次計算中"
COMPUTING_NOTE = "{latest} 的結論還在計算中，以下是 {shown} 的結論。"
ETF_HOLDING = "ETF 不在規則範圍，沒有出場條件；大盤條件與參考價位仍可看。"
EARLY_PURCHASE = "買進日早於保留的日資料，無法計算買進以來的報酬。"
NOT_RULE_BOUGHT = "這檔不是依規則買的，歷史勝率不適用。"
UNKNOWN_PURCHASE = (
    "買進前的名單沒有資料可查（太早，或當時還沒有需要的指標），"
    "無法判斷是否依規則買進，歷史勝率不適用。"
)
# The review day's snapshot predates the indicators a list is ranked by.
UNRANKED_LIST = (
    "{day} 的選股資料沒有這份名單需要的指標（指標是之後才加入的），"
    "下一次名單更新後才會有名單。"
)
UNRANKED_STOCK = (
    "{day} 的選股資料沒有名單需要的指標（指標是之後才加入的），下一次名單更新後才能判斷。"
)

# The active rulebook's newest day, shared between requests (it holds the whole market's
# snapshots, so only the newest entries are kept). The key follows the stored data; the time
# limit covers what the key cannot see, e.g. a snapshot of the same day computed again.
_current_cache = ResultCache(max_entries=2, ttl_seconds=300.0)

_INDEX_NAMES = {"TW": "加權指數", "TWO": "櫃買指數"}
_EXIT_LABELS = {
    "market_off": "大盤轉弱",
    "rank_drop": "掉出名單",
    "time_stop": "持有到期",
    "take_profit": "停利",
    "ma_break": "跌破均線",
}
_AVOID_LABELS = {"disposition": "處置股", "margin_crowded_weak": "融資擁擠且弱勢"}
_GRADE_ORDER: dict[OddsGrade | None, int] = {"enough": 0, "weak": 1, "poor": 2, None: 3}


@cache
def packaged_rulebooks() -> tuple[Rulebook, ...]:
    return tuple(rules.load_rulebooks(PRESET_BY_KEY))


def marker_id(rulebook_id: str) -> str:
    """The ``playbook_days`` id of a rulebook's ledger markers (``~`` is not allowed in ids).
    A review day's marker keeps its ranks and liquid symbols longer than the snapshots last."""
    return f"~{rulebook_id}"[:64]


def _week(day: date) -> tuple[int, int]:
    return day.isocalendar()[:2]


def _last_of_week(day: date) -> bool:
    """Whether the exchange calendar has no later session in the week of ``day``."""
    return _week(next_trading_day(day)) != _week(day)


def review_days(sessions: Sequence[date]) -> list[date]:
    """The review days among ``sessions`` (ascending, nothing after the day asked about)."""
    out = [a for a, b in zip(sessions, sessions[1:], strict=False) if _week(a) != _week(b)]
    if len(sessions) and _last_of_week(sessions[-1]):
        out.append(sessions[-1])
    return out


def review_known_on(sessions: Sequence[date]) -> dict[date, date]:
    """Each review day -> the session after whose close it was known to be one: the day itself,
    or the next session when the week ended early without notice."""
    following = dict(zip(sessions, sessions[1:], strict=False))
    return {
        day: day if _last_of_week(day) else following[day] for day in review_days(sessions)
    }


def entry_review_days(rulebook: Rulebook, reviews: Sequence[date]) -> list[date]:
    """The review days that open new entries under this rulebook."""
    return [
        day
        for index, day in enumerate(reviews)
        if rules.is_entry_review(rulebook.entry, day, reviews[index - 1] if index else None)
    ]


def next_entry_review(rulebook: Rulebook, reviews: Sequence[date], as_of: date) -> date | None:
    """The first scheduled review after ``as_of`` that opens new entries. ``reviews`` are the
    known ones up to ``as_of``; closures without notice are not known in advance."""
    previous = reviews[-1] if reviews else None
    day = as_of
    for _ in range(NEXT_REVIEW_SESSIONS):
        day = next_trading_day(day)
        if not _last_of_week(day):
            continue
        if rules.is_entry_review(rulebook.entry, day, previous):
            return day
        previous = day
    return None


def rank_setup(
    rulebook: Rulebook, setup: RulebookSetup, rows: Sequence[MarketFactorSnapshot]
) -> dict[str, int]:
    """symbol -> rank of one setup on one snapshot: the preset's screen and order with the
    rulebook's minimum turnover. Stocks without a sort value are not ranked."""
    preset = PRESET_BY_KEY[setup.preset]
    low, high = None, None
    for item in preset["filters"]:
        if item["key"] == "avg_turnover_20d":
            low, high = item.get("min"), item.get("max")
    if rulebook.min_turnover > 0:
        low = max(low or 0, rulebook.min_turnover)
    ordered = select_rows(
        rows,
        filters=preset["filters"],
        bounds={"avg_turnover_20d": (low, high)},
        sort=preset["sort"],
        order=preset["order"],
        exclude_risk=preset.get("exclude_risk", True),
        accept=lambda row: snapshot_value(row, preset["sort"]) is not None,
    )
    return {row.symbol: position for position, row in enumerate(ordered, 1)}


def liquid_symbols(rulebook: Rulebook, rows: Sequence[MarketFactorSnapshot]) -> list[str]:
    """What the baseline buys on a review day, in history and in the live record alike: every
    stock with the rulebook's minimum turnover, without 處置股 (no preset lists those)."""
    return sorted(
        row.symbol
        for row in rows
        if (turnover := snapshot_value(row, "avg_turnover_20d")) is not None
        and turnover >= rulebook.min_turnover
        and "disposition" not in row.flags
    )


def _inputs_present(setup: RulebookSetup, row: MarketFactorSnapshot) -> bool:
    preset = PRESET_BY_KEY[setup.preset]
    keys = [preset["sort"], *preset.get("requires", [])]
    return all(snapshot_value(row, key) is not None for key in keys)


def _waiting_note(latest: date, missing: Sequence[str], shown: date, today: date) -> str:
    when = "今天" if latest == today else f"{month_day(latest)} "
    return f"{when}的{'、'.join(missing)}還沒公布，以下是 {month_day(shown)} 的結論。"


def _deadline(day: date) -> datetime:
    """Until when the previous day is shown while ``day`` lacks data."""
    return datetime.combine(day + timedelta(days=1), time(DEADLINE_HOUR), TAIPEI)


@dataclass
class _DataState:
    latest: date  # the newest day with any data
    day: date  # the day the conclusions are about
    complete: bool  # that day's data
    note: str | None
    missing: tuple[str, ...] = ()  # of ``latest``, while an earlier day is shown

    @property
    def current(self) -> bool:
        return self.complete and self.day == self.latest


@dataclass
class _Memo:
    """What readers of the same stored day can share (no repository in it)."""

    calendar: list[date] | None = None
    # (rulebook id, version, setup, day) -> ranks; None: that day cannot be ranked
    ranks: dict[tuple[str, int, str, date], dict[str, int] | None] = field(default_factory=dict)
    # (rulebook id, version) -> review day -> setup -> ranks, from the ledger's markers
    reviews: dict[tuple[str, int], dict[date, dict[str, dict[str, int]]]] = field(
        default_factory=dict
    )


class _Reader:
    """Memoised reads for one request or one build."""

    def __init__(self, repository: QuantRepository, memo: _Memo | None = None) -> None:
        self.repository = repository
        self.memo = memo or _Memo()
        self._snapshots: dict[date, list[MarketFactorSnapshot]] = {}

    async def calendar(self, until: date) -> list[date]:
        if self.memo.calendar is None:
            found = await self.repository.list_market_trading_dates(
                None, as_of=None, limit=CALENDAR_SESSIONS
            )
            self.memo.calendar = sorted(found)
        return self.memo.calendar[: bisect_right(self.memo.calendar, until)]

    async def snapshot_day(self, until: date) -> date | None:
        return await self.repository.latest_market_factor_date(VERSION, until)

    async def snapshot(self, day: date) -> list[MarketFactorSnapshot]:
        """The snapshot of exactly ``day``; empty when there is none."""
        if day not in self._snapshots:
            self._snapshots[day] = await self.repository.list_market_factors(day, VERSION)
        return self._snapshots[day]

    async def ranks(
        self, rulebook: Rulebook, setup: RulebookSetup, day: date
    ) -> dict[str, int] | None:
        """``rank_setup`` of ``day``; None when that day cannot be ranked: no snapshot, or one
        in which no stock has the setup's inputs (they were added later). An empty dict means
        the inputs are there and no stock qualifies."""
        key = (rulebook.id, rulebook.version, setup.key, day)
        if key not in self.memo.ranks:
            rows = await self.snapshot(day)
            ranks = rank_setup(rulebook, setup, rows)
            rankable = ranks or any(_inputs_present(setup, row) for row in rows)
            self.memo.ranks[key] = ranks if rankable else None
        return self.memo.ranks[key]

    async def review_ranks(
        self, rulebook: Rulebook, setup: RulebookSetup, day: date
    ) -> dict[str, int] | None:
        """The ranks of a review day down to ``keep_top`` at least: from the ledger's marker,
        which outlives the snapshot, else from the snapshot."""
        key = (rulebook.id, rulebook.version)
        if key not in self.memo.reviews:
            stored = await self.repository.list_playbook_days(marker_id(rulebook.id), key[1])
            self.memo.reviews[key] = {
                row.review_date: row.payload["ranks"]
                for row in stored
                if row.review_date is not None and "ranks" in row.payload
            }
        found = self.memo.reviews[key].get(day)
        if found is not None and setup.key in found:
            return found[setup.key]
        return await self.ranks(rulebook, setup, day)


@dataclass
class _Context:
    """Everything one rulebook says about one day, shared by all its stocks."""

    rulebook: Rulebook
    ref: RulebookRef
    as_of: date
    sessions: list[date]
    reviews: list[date]
    list_reviews: list[date]  # entry reviews that have a snapshot, oldest first
    review_date: date | None
    rows: dict[str, MarketFactorSnapshot]  # newest snapshot up to as_of
    snapshot_date: date | None
    review_rows: dict[str, MarketFactorSnapshot]
    ranks: dict[str, dict[str, int]]  # setup key -> ranks on the review date
    ranks_now: dict[str, dict[str, int]]
    unranked: frozenset[str]  # setup keys the review date's snapshot cannot rank at all
    market: MarketState
    stats: PlaybookStats | None
    crowded: dict[str, bool | None]
    margin_usage: dict[str, float | None]
    # The market rule's share after each index session, for holdings judged day by day.
    exposures: tuple[list[date], np.ndarray]

    def exposure_on(self, day: date) -> float:
        """A session without an index close keeps the last known state; before any, holding."""
        days, values = self.exposures
        place = bisect_right(days, day) - 1
        return float(values[place]) if place >= 0 else 1.0

    def odds(self, setup: str) -> tuple[Odds | None, Odds | None, OddsGrade | None, OddsState]:
        if self.stats is None:
            return None, None, None, "computing"
        found = self.stats.setups.get(setup)
        if found is None or found.normal is None:
            return None, found.market_ignored if found else None, None, "insufficient"
        return found.normal, found.market_ignored, found.evidence_grade, "ready"

    @property
    def sessions_elapsed(self) -> int:
        """Sessions from the review day to the day, both included."""
        if self.review_date is None:
            return 0
        return sum(1 for day in self.sessions if day >= self.review_date)


    @property
    def entry_open(self) -> bool:
        """Whether the market rule and the list's validity let a listed stock be bought."""
        exposure = self.market.exposure
        return (
            exposure is not None
            and exposure > 0
            and self.review_date is not None
            and self.sessions_elapsed <= self.rulebook.entry.valid_sessions
        )


@dataclass
class _Assessment:
    status: PlaybookStatus
    headline: str
    reason: str
    matches: list[SetupMatch] = field(default_factory=list)  # primary first
    avoid: list[AvoidReason] = field(default_factory=list)
    odds: Odds | None = None
    odds_ignored: Odds | None = None
    grade: OddsGrade | None = None
    odds_state: OddsState = "unavailable"


def _assess(context: _Context, symbol: str) -> _Assessment:
    """The status of spec section 6, first match first."""
    rulebook = context.rulebook
    row = context.rows.get(symbol)
    if row is None:
        return _Assessment("insufficient", "資料不足", "沒有這檔的選股資料（可能上市時間太短）。")
    if context.review_date is None:
        return _Assessment("insufficient", "資料不足", "還沒有名單日的選股資料。")

    matches = []
    for setup in rulebook.setups:
        rank = context.ranks[setup.key].get(symbol)
        if rank is not None and rank <= setup.top_n:
            odds, _, grade, _ = context.odds(setup.key)
            match = SetupMatch(
                key=setup.key,
                label=setup.label,
                rank=rank,
                rank_now=context.ranks_now[setup.key].get(symbol),
                evidence_grade=grade,
            )
            expectancy = odds.expectancy_pct if odds else float("-inf")
            matches.append(((_GRADE_ORDER[grade], -expectancy, rank), match))
    matches = [match for _, match in sorted(matches, key=lambda item: item[0])]

    if all(setup.key in context.unranked for setup in rulebook.setups):
        reason = UNRANKED_STOCK.format(day=month_day(context.review_date))
        return _Assessment("insufficient", "資料不足", reason)
    review_row = context.review_rows.get(symbol)
    if not matches and not any(
        review_row is not None and _inputs_present(setup, review_row) for setup in rulebook.setups
    ):
        return _Assessment("insufficient", "資料不足", "名單需要的資料還不齊，無法判斷。")

    out = _Assessment("wait", "", "", matches=matches)
    if matches:
        out.odds, out.odds_ignored, out.grade, out.odds_state = context.odds(matches[0].key)

    for rule in rulebook.avoid:
        if rules.avoid_holds(rule, flags=row.flags, crowded_weak=context.crowded.get(symbol)):
            label = _AVOID_LABELS[rule.kind]
            text = rules.describe_avoid(rule)
            out.avoid.append(AvoidReason(key=rule.kind, label=label, text=text))
    if out.avoid:
        out.status = "avoid"
        out.headline = "符合避開條件：" + "、".join(item.label for item in out.avoid)
        out.reason = "符合規則的避開條件，不進場。"
        return out
    if not matches:
        out.status, out.headline = "not_listed", "不在名單"
        out.reason = "規則對這檔沒有意見，不代表會跌。"
        return out

    exposure = context.market.exposure
    if exposure is None:
        out.headline = "這檔在名單內，在等大盤資料"
        out.reason = "大盤收盤資料不足，無法判斷大盤規則。"
    elif exposure <= 0:
        out.headline = "這檔在名單內，大盤還沒轉強"
        out.reason = "大盤規則目前空手，轉為可進場後才動作。"
    elif context.sessions_elapsed > rulebook.entry.valid_sessions:
        out.headline = "在名單內，在等下一次檢查名單"
        out.reason = "這次名單的有效期已過。"
    elif out.odds_state == "computing":
        out.headline, out.reason = "歷史勝率計算中", "統計還沒算完，先不給可進場。"
    elif out.grade != "enough":
        out.headline = "歷史成績未達門檻，先等待"
        out.reason = {
            "weak": "每筆平均大於零，但超額或前後段沒有全部通過。",
            "poor": "樣本不足，或每筆平均沒有大於零。",
        }.get(out.grade or "", "沒有可用的歷史成績。")
    else:
        out.status, out.headline = "enter", "符合進場條件"
        out.reason = "名單與大盤規則都通過，歷史成績達到門檻。"
    return out


# --------------------------------------------------------------------------- conditions


def _market_condition(rulebook: Rulebook, market: MarketState) -> Condition:
    exposure = market.exposure
    status: ConditionStatus = "unknown" if exposure is None else "pass" if exposure > 0 else "fail"
    actual = "無資料"
    needed = ""
    timing = market.timing
    if exposure is not None:
        actual = "大盤規則持股中" if exposure > 0 else "大盤規則空手"
        if timing and timing.threshold and market.close is not None:
            gap = timing.threshold.distance_pct
            side = "高於" if gap >= 0 else "低於"
            actual = (
                f"{market.index_name} {market.close:,.0f} 點，"
                f"{side} {timing.window} 日均線 {abs(gap):.1f}%"
            )
            if crossed(exposure, gap):
                turn = "轉為空手" if exposure > 0 else "轉為可進場"
                needed = (
                    f"已在均線{'下' if exposure > 0 else '上'}方連續 {timing.streak_days} 日，"
                    f"再 {timing.days_needed} 日就{turn}"
                )
            elif exposure <= 0:
                needed = f"還差 {timing.threshold.move_needed_pct:+.1f}% 才到今天的均線"
                if moved := line_moved_text(market.line_change_5d):
                    needed += f"；均線每天會變，{moved}"
    return Condition(
        key="market",
        label="大盤規則",
        status=status,
        actual_text=actual,
        required_text=rules.describe_market(rulebook.market),
        needed_text=needed,
        in_stats=True,
        fact_ids=["market.state"],
    )


@dataclass(frozen=True)
class _Position:
    """Where one stock stands against the exits; the holding fields are None without one."""

    market: MarketState
    ranked: bool  # a snapshot exists to take the rank from
    rank: int | None
    levels: np.ndarray
    sessions_held: int | None = None
    return_pct: float | None = None
    early_purchase: bool = False  # before the stored prices: the return cannot be told


def _exit_condition(
    rule: ExitRule,
    setups: Sequence[RulebookSetup],
    position: _Position,
    triggered_on: date | None = None,
) -> Condition:
    status: ConditionStatus = "fail"
    actual = needed = ""
    facts: list[str] = []
    market = position.market
    match rule:
        case MarketOffExit():
            facts = ["market.state"]
            if market.exposure is None:
                status, actual = "unknown", "無資料"
            else:
                off = market.exposure <= 0
                status, actual = ("pass" if off else "fail"), (
                    "大盤規則空手" if off else "大盤規則持股中"
                )
                timing = market.timing
                if not off and timing and timing.streak_days:
                    needed = f"跌破均線連續 {timing.streak_days} 日，再 {timing.days_needed} 日觸發"
        case RankDropExit():
            keep_top = max(setup.keep_top for setup in setups)
            if not position.ranked:
                status, actual = "unknown", "無資料"
            else:
                # The newest rank is only a warning: the rule looks at review days, whose
                # result arrives as ``triggered_on``.
                actual = "失去名次" if position.rank is None else f"第 {position.rank} 名"
                if position.rank is None or position.rank > keep_top:
                    needed = "週檢查日仍如此才觸發"
                else:
                    needed = f"還差 {keep_top - position.rank + 1} 名"
        case TimeStopExit():
            if position.sessions_held is None:
                actual = "買進後開始起算"
            else:
                actual = f"已持有 {position.sessions_held} 個交易日"
                left = rule.sessions - position.sessions_held
                needed = f"還有 {left} 個交易日" if left > 0 else ""
                status = "pass" if position.sessions_held + 1 >= rule.sessions else "fail"
        case TakeProfitExit():
            if position.early_purchase:
                status, actual = "unknown", "買進日太早，資料不足"
            elif position.return_pct is None:
                actual = "買進後以買進價起算"
            else:
                actual = f"比買進價 {position.return_pct:+.1f}%"
                status = "pass" if position.return_pct >= rule.pct - 1e-9 else "fail"
                if status == "fail":
                    needed = f"還差 {rule.pct - position.return_pct:.1f}%"
        case MaBreakExit():
            if len(position.levels) < rule.window:
                status, actual = "unknown", "無資料"
            else:
                recent = position.levels[-rule.window :]
                gap = (float(recent[-1]) / float(recent.mean()) - 1) * 100
                actual = f"距 {rule.window} 日均線 {gap:+.1f}%"
                off = market.exposure is not None and market.exposure <= 0
                status = "pass" if gap < 0 and (off or not rule.only_when_market_off) else "fail"
    if triggered_on is not None:
        status, needed = "pass", f"{month_day(triggered_on)} 收盤起成立"
    return Condition(
        key=rule.kind,
        label=_EXIT_LABELS[rule.kind],
        status=status,
        actual_text=actual,
        required_text=rules.describe_exit(rule, setups),
        needed_text=needed,
        in_stats=True,
        fact_ids=facts,
    )


def _partial(rule: ExitRule) -> bool:
    return isinstance(rule, TakeProfitExit) and rule.fraction < 1


@dataclass
class _ExitLog:
    """Which exits hold on a holding, day by day. One that no longer holds (the market turned
    back, the rank came back at a later review) is over: the rules sold then, but it is no
    reason to sell today."""

    since: dict[str, date] = field(default_factory=dict)  # hold now: first day of this run
    past: dict[str, date] = field(default_factory=dict)  # over: the first day it ever held

    def add(self, rule: ExitRule, day: date, context: rules.ExitContext) -> None:
        kind = rule.kind
        if isinstance(rule, RankDropExit) and not context.is_review_day:
            return  # judged on review days only; in between the last answer stands
        if rules.exit_holds(rule, context):
            self.since.setdefault(kind, day)
        elif kind in self.since and not _partial(rule):  # a partial sale is done once
            self.past.setdefault(kind, self.since.pop(kind))


def _entry_conditions(context: _Context, symbol: str, result: _Assessment) -> list[Condition]:
    rulebook = context.rulebook
    by_key = {setup.key: setup for setup in rulebook.setups}
    review_row = context.review_rows.get(symbol)
    out = []
    matched = [by_key[match.key] for match in result.matches]
    for setup in matched or rulebook.setups:
        rank = context.ranks.get(setup.key, {}).get(symbol)
        if setup in matched:
            status, actual = "pass", f"第 {rank} 名"
        elif review_row is None or not _inputs_present(setup, review_row):
            status, actual = "unknown", "無資料"
        else:
            status, actual = "fail", "未上榜" if rank is None else f"第 {rank} 名"
        out.append(
            Condition(
                key=f"listed_{setup.key}",
                label=f"{setup.label}名單",
                status=status,
                actual_text=actual,
                required_text=f"名單日前 {setup.top_n} 名",
                in_stats=True,
                fact_ids=[f"stock.rank.{setup.key}", f"rule.top_n.{setup.key}"],
            )
        )
    out.append(_market_condition(rulebook, context.market))
    if result.matches:
        valid = rulebook.entry.valid_sessions
        elapsed = context.sessions_elapsed
        out.append(
            Condition(
                key="window",
                label="名單有效期",
                status="pass" if elapsed <= valid else "fail",
                actual_text=f"名單日起第 {elapsed} 個交易日",
                required_text=f"名單日起 {valid} 個交易日內",
                in_stats=True,
                fact_ids=["entry.sessions_left", "entry.valid_until"] if elapsed <= valid else [],
            )
        )
    row = context.rows.get(symbol)
    for rule in rulebook.avoid:
        holds = None
        if row is not None:
            holds = rules.avoid_holds(
                rule, flags=row.flags, crowded_weak=context.crowded.get(symbol)
            )
        if isinstance(rule, MarginCrowdedWeakAvoid):
            usage = context.margin_usage.get(symbol)
            actual = "無資料" if usage is None else f"融資使用率約 {usage:.1f}%（估計）"
            fact_ids = ["risk.margin_usage_pct", "trend.ret_60d"]
        else:
            actual = "無資料" if holds is None else "是處置股" if holds else "不是處置股"
            fact_ids = ["risk.disposition"]
        out.append(
            Condition(
                key=f"avoid_{rule.kind}",
                label=f"避開：{_AVOID_LABELS[rule.kind]}",
                status="unknown" if holds is None else "fail" if holds else "pass",
                actual_text=actual,
                required_text=rules.describe_avoid(rule),
                in_stats=not isinstance(rule, MarginCrowdedWeakAvoid),
                fact_ids=fact_ids,
            )
        )
    return out


# --------------------------------------------------------------------------- the service


class PlaybookService:
    def __init__(
        self,
        repository: QuantRepository,
        *,
        rulebooks: Sequence[Rulebook] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.rulebooks = list(rulebooks if rulebooks is not None else packaged_rulebooks())
        self.clock = clock

    @property
    def active(self) -> Rulebook:
        return rules.active_rulebook(self.rulebooks)

    async def review_day(self, as_of: date) -> date | None:
        """The newest review day on or before ``as_of``."""
        found = review_days(await _Reader(self.repository).calendar(as_of))
        return found[-1] if found else None

    # ------------------------------------------------------------------ data readiness

    async def _missing(self, reader: _Reader, day: date) -> list[str]:
        """What of ``day``'s data has not arrived."""
        repo, rulebook = self.repository, self.active
        missing = []
        if await reader.snapshot_day(day) != day:
            missing.append("選股資料")
        flow = await repo.market_flow_through(day)
        if flow.get("TW") != day or flow.get("TWO") != day:
            missing.append("法人買賣超")

        reviews = entry_review_days(rulebook, review_days(await reader.calendar(day)))
        listed: set[str] = set()
        for review in reversed(reviews):
            found = [await reader.ranks(rulebook, setup, review) for setup in rulebook.setups]
            if any(ranks is not None for ranks in found):
                for setup, ranks in zip(rulebook.setups, found, strict=True):
                    listed |= {s for s, rank in (ranks or {}).items() if rank <= setup.top_n}
                break
        if listed:
            rows = await repo.list_market_stock_rows(sorted(listed), [day])
            have = {row.symbol for row in rows if row.margin_balance is not None}
            if len(have) < MARGIN_COVERAGE * len(listed):
                missing.append("融資融券")

        index = rules.market_index(rulebook.market)
        if index is not None:
            closes = await repo.list_index_closes(index, end=day)
            if not closes or closes[-1].trading_date != day:
                missing.append(f"{_INDEX_NAMES[index]}收盤")
        return missing

    async def _data_state(self, reader: _Reader, now: datetime) -> _DataState | None:
        today = now.astimezone(TAIPEI).date()
        sessions = await reader.calendar(today)
        index = rules.market_index(self.active.market)
        closes = [] if index is None else await self.repository.list_index_closes(index, end=today)
        latest = max(
            [day for day in (sessions[-1:] + [row.trading_date for row in closes[-1:]])],
            default=None,
        )
        if latest is None:
            return None
        missing = await self._missing(reader, latest)
        if not missing:
            return _DataState(latest, latest, True, None)
        previous = [day for day in sessions if day < latest]
        if now < _deadline(latest) and previous:
            day = previous[-1]
            return _DataState(
                latest,
                day,
                not await self._missing(reader, day),
                _waiting_note(latest, missing, day, today),
                tuple(missing),
            )
        note = f"{month_day(latest)} 的{'、'.join(missing)}缺漏，以下結論可能不完整。"
        return _DataState(latest, latest, False, note)

    async def _newest_day(self, today: date) -> date | None:
        """The newest day with any data, from two indexed reads."""
        days = await self.repository.list_market_trading_dates(None, as_of=None, limit=1)
        index = rules.market_index(self.active.market)
        if index is not None:
            days = [*days, await self.repository.latest_index_close_date(index)]
        return max((day for day in days if day is not None and day <= today), default=None)

    # ------------------------------------------------------------------ the day's context

    async def _ref(self, rulebook: Rulebook) -> RulebookRef:
        ref = rulebook.ref()
        if ref.active_since is None and rulebook.status == "active":
            ref.active_since = await self.repository.first_playbook_day(
                rulebook.id, rulebook.version
            )
        return ref

    async def _market(
        self, rulebook: Rulebook, as_of: date
    ) -> tuple[MarketState, tuple[list[date], np.ndarray]]:
        """The market rule after ``as_of``, and its share after every index session."""
        rule = rulebook.market
        index = rules.market_index(rule)
        if index is None:
            exposure = rules.exposure_by_session(rule, [1.0])
            return MarketState(as_of, float(exposure[-1]), "大盤"), ([date.min], exposure)
        name = _INDEX_NAMES[index]
        closes = [
            (row.trading_date, row.close)
            for row in await self.repository.list_index_closes(index, end=as_of)
        ]
        history = unbroken_tail(closes)
        if len(history) < rules.min_history(rule):
            return MarketState(as_of, None, name), ([], np.empty(0))
        exposures = rules.exposure_by_session(rule, [close for _, close in history])
        by_day = ([day for day, _ in history], exposures)
        if history[-1][0] != as_of:
            return MarketState(as_of, None, name), by_day
        timing = market_timing(index, closes)
        if (getattr(rule, "window", None), getattr(rule, "confirm", None)) != (
            timing.window,
            timing.confirm,
        ):
            return MarketState(as_of, float(exposures[-1]), name, history[-1][1]), by_day
        change, moved = index_moves([close for _, close in history], timing.window)
        return (
            MarketState(
                as_of, float(exposures[-1]), name, history[-1][1], timing, change, moved
            ),
            by_day,
        )

    async def _context(self, reader: _Reader, rulebook: Rulebook, as_of: date) -> _Context:
        sessions = await reader.calendar(as_of)
        reviews = review_days(sessions)
        entry_reviews = entry_review_days(rulebook, reviews)
        # Newest first until the snapshots run out (only the retained ones exist).
        review_date = None
        list_reviews: list[date] = []
        for day in reversed(entry_reviews):
            if await reader.snapshot_day(day) != day:
                if review_date is None:
                    continue
                break
            review_date = review_date or day
            list_reviews.insert(0, day)
            if len(list_reviews) >= 2:
                break

        snapshot_date = await reader.snapshot_day(as_of)
        rows = await reader.snapshot(snapshot_date) if snapshot_date else []
        review_rows = await reader.snapshot(review_date) if review_date else []
        ranks: dict[str, dict[str, int]] = {}
        ranks_now: dict[str, dict[str, int]] = {}
        unranked = set()
        for setup in rulebook.setups:
            found = await reader.ranks(rulebook, setup, review_date) if review_date else None
            ranks[setup.key] = found or {}
            if review_date and found is None:
                unranked.add(setup.key)
            found = await reader.ranks(rulebook, setup, snapshot_date) if snapshot_date else None
            ranks_now[setup.key] = found or {}

        crowded: dict[str, bool | None] = {}
        usage: dict[str, float | None] = {}
        liquid = [
            row
            for row in rows
            if snapshot_value(row, "avg_turnover_20d") is not None
            and snapshot_value(row, "avg_turnover_20d") >= rulebook.min_turnover
        ]
        if liquid and snapshot_date:
            stored: list[MarketStockDay] = await self.repository.list_market_stock_rows(
                [row.symbol for row in liquid], [snapshot_date]
            )
            balances = {
                row.symbol: row.margin_balance for row in stored if row.margin_balance is not None
            }
            usage = {
                row.symbol: estimated_margin_usage_pct(
                    balances.get(row.symbol), row.metrics.get("market_cap"), row.close
                )
                for row in liquid
            }
            returns = {row.symbol: row.metrics.get("ret_60d") for row in liquid}
            for rule in rulebook.avoid:
                if isinstance(rule, MarginCrowdedWeakAvoid):
                    crowded = rules.margin_crowded_weak(rule, usage, returns)

        stats = await self.repository.latest_playbook_stats(
            rulebook.id, rulebook.version, rules.spec_hash(rulebook)
        )
        market, exposures = await self._market(rulebook, as_of)
        return _Context(
            rulebook=rulebook,
            ref=await self._ref(rulebook),
            as_of=as_of,
            sessions=sessions,
            reviews=reviews,
            list_reviews=list_reviews,
            review_date=review_date,
            rows={row.symbol: row for row in rows},
            snapshot_date=snapshot_date,
            review_rows={row.symbol: row for row in review_rows},
            ranks=ranks,
            ranks_now=ranks_now,
            unranked=frozenset(unranked),
            market=market,
            exposures=exposures,
            stats=stats,
            crowded=crowded,
            margin_usage=usage,
        )

    async def _weeks_on_list(
        self, reader: _Reader, context: _Context, setup: RulebookSetup, symbol: str
    ) -> int:
        """Lists in a row, ending at the current one, with the stock in them."""
        count = 0
        for day in reversed(entry_review_days(context.rulebook, context.reviews)):
            if context.review_date is None or day > context.review_date:
                continue
            ranks = await reader.review_ranks(context.rulebook, setup, day)
            if ranks is None or ranks.get(symbol, setup.top_n + 1) > setup.top_n:
                break
            count += 1
        return count

    # ------------------------------------------------------------------ the daily payload

    async def build_day(
        self, now: datetime | None = None, *, trading_date: date | None = None
    ) -> list[PlaybookDay]:
        """Store the day of every rulebook that is not retired and return the stored rows.

        The day is ``trading_date``, else the newest one that may be published: while data is
        missing the previous day is used until 06:00 of the next day, after which the day is
        stored with ``data_complete`` False. Rebuilding with unchanged data changes nothing,
        and a complete row is never replaced by an incomplete one.
        """
        now = now or self.clock()
        reader = _Reader(self.repository)
        state = None
        if trading_date is None:
            state = await self._data_state(reader, now)
            if state is None:
                return []
            day = state.day
        else:
            day = trading_date
        missing = await self._missing(reader, day)
        note = None
        if missing:
            note = f"{month_day(day)} 的{'、'.join(missing)}缺漏，以下結論可能不完整。"

        out = []
        for rulebook in self.rulebooks:
            if rulebook.status == "retired":
                continue
            stored = await self.repository.get_playbook_day(rulebook.id, rulebook.version, day)
            if stored is not None and stored.data_complete and missing:
                data, review_date, complete = dict(stored.payload), stored.review_date, True
                data.pop("waiting", None)
            else:
                context = await self._context(reader, rulebook, day)
                payload = await self._today_payload(reader, context, not missing, note)
                if payload.rulebook and payload.rulebook.active_since is None:
                    payload.rulebook.active_since = day if rulebook.status == "active" else None
                data, review_date = payload.model_dump(mode="json"), context.review_date
                complete = not missing
            if state is not None and state.missing:
                # Read by ``today``, which would otherwise have to work it out per request.
                data["waiting"] = {
                    "latest": state.latest.isoformat(),
                    "missing": list(state.missing),
                }
            if stored is not None and stored.payload == data:
                out.append(stored)
                continue
            row = PlaybookDay(
                rulebook_id=rulebook.id,
                version=rulebook.version,
                trading_date=day,
                review_date=review_date,
                data_complete=complete,
                payload=data,
                created_at=now,
            )
            await self.repository.save_playbook_day(row)
            out.append(row)
        return out

    async def _today_payload(
        self, reader: _Reader, context: _Context, complete: bool, note: str | None
    ) -> PlaybookToday:
        rulebook = context.rulebook
        listed: dict[str, list[str]] = {}
        for setup in rulebook.setups:
            listed[setup.key] = [
                symbol
                for symbol, rank in context.ranks[setup.key].items()
                if rank <= setup.top_n
            ]
        lists, dropped = [], []
        previous = [day for day in context.list_reviews if day != context.review_date]
        for setup in rulebook.setups:
            odds, _, grade, odds_state = context.odds(setup.key)
            unranked = setup.key in context.unranked
            entries = []
            for symbol in sorted(listed[setup.key], key=context.ranks[setup.key].__getitem__):
                row = context.rows.get(symbol) or context.review_rows[symbol]
                result = _assess(context, symbol)
                weeks = await self._weeks_on_list(reader, context, setup, symbol)
                entries.append(
                    TodayEntry(
                        symbol=symbol,
                        name=row.name,
                        market=row.market,
                        rank=context.ranks[setup.key][symbol],
                        rank_now=context.ranks_now[setup.key].get(symbol),
                        status=result.status,
                        reason_text=result.headline,
                        is_new=weeks <= 1,
                        weeks_on_list=weeks,
                        listed_text=rules.describe_listed(rulebook.entry, weeks),
                        on_both_lists=sum(symbol in found for found in listed.values()) > 1,
                        close=row.close,
                        change_pct=row.change_pct,
                    )
                )
            lists.append(
                TodayList(
                    setup=setup.key,
                    label=setup.label,
                    odds=odds,
                    odds_state=odds_state,
                    evidence_grade=grade,
                    entries=entries,
                    note=UNRANKED_LIST.format(day=month_day(context.review_date))
                    if unranked
                    else None,
                )
            )
            if previous and not unranked:  # without a new list nothing has dropped out
                before = await reader.ranks(rulebook, setup, previous[-1]) or {}
                names = {row.symbol: row.name for row in await reader.snapshot(previous[-1])}
                dropped += [
                    DroppedEntry(setup=setup.key, symbol=symbol, name=names[symbol])
                    for symbol, rank in before.items()
                    if rank <= setup.top_n and symbol not in listed[setup.key]
                ]
        return PlaybookToday(
            as_of=context.as_of,
            review_date=context.review_date,
            data_complete=complete,
            data_note=note,
            rulebook=context.ref,
            market=self._today_market(context),
            lists=lists,
            dropped=dropped,
            refresh_text=rules.describe_refresh(rulebook.entry) + "。",
            record_line=await self._record_line(rulebook),
        )

    @staticmethod
    def _today_market(context: _Context) -> TodayMarket | None:
        market, rule = context.market, context.rulebook.market
        exposure = market.exposure
        if exposure is None:
            return None
        if exposure <= 0:
            state = "大盤規則：空手，今天不進新股票"
        elif exposure >= 1:
            state = "大盤規則：持股中，可以進場"
        else:
            state = f"大盤規則：持股 {exposure * 100:g}%，可以進場"

        change = rules.describe_market(rule)
        summary = ""
        timing = market.timing
        if timing and timing.threshold and market.close is not None:
            turn = "跌破" if exposure > 0 else "站上"
            line = timing.threshold
            now = f"現在 {market.close:,.0f} 點，均線 {line.value:,.0f} 點"
            if crossed(exposure, line.distance_pct):
                result = "轉為空手" if exposure > 0 else "轉為可進場"
                now += f"）。目前已連續 {timing.streak_days} 日，"
                now += f"再 {timing.days_needed} 日就{result}。"
            else:
                side = "上" if exposure > 0 else "下"
                now += f"，差 {line.move_needed_pct:+.1f}%）。"
                if moved := line_moved_text(market.line_change_5d):
                    now += f"均線{moved}。"
                now += f"目前還在均線{side}方，連續日數還沒開始算。"
            change = (
                f"什麼時候改變：{market.index_name}收盤連續 {timing.confirm} 日{turn} "
                f"{timing.window} 日均線（{now}"
            )
        if timing and timing.summary and timing.summary.exits:
            exits, cheaper = timing.summary.exits, timing.summary.cheaper
            summary = f"這條規則 {exits} 次出場有 {cheaper} 次買回更便宜"
            summary += "，價值在躲開少數幾次大跌。" if cheaper * 2 < exits else "。"
        return TodayMarket(
            exposure=exposure, state_text=state, change_text=change, summary_text=summary
        )

    async def _record_line(self, rulebook: Rulebook) -> RecordLine:
        """Counts of the live book; no percentage is ever given here."""
        trades = await self.repository.list_playbook_results(
            rulebook_id=rulebook.id, version=rulebook.version, book="live"
        )
        closed = [t for t in trades if t.state == "closed" and t.net_return_pct is not None]
        wins = sum(t.net_return_pct > 0 for t in closed)
        losses = len(closed) - wins
        still_open = sum(t.state == "open" for t in trades)
        if not closed:
            text = "上線以來還沒有結束的紀錄。"
        else:
            text = f"上線以來結束 {len(closed)} 筆：{wins} 賺 {losses} 賠"
            weeks = {(t.entry_date or t.review_date).isocalendar()[:2] for t in closed}
            few = len(closed) < RECORD_MIN_CLOSED or len(weeks) < RECORD_MIN_ENTRY_WEEKS
            text += "，筆數太少還不算勝率。" if few else "。"
        return RecordLine(
            closed=len(closed), wins=wins, losses=losses, open=still_open, text=text
        )

    async def today(self, now: datetime | None = None) -> PlaybookToday:
        """The stored day of the active rulebook; nothing is computed beyond noting that a
        newer day is still waiting."""
        rulebook = self.active
        now = now or self.clock()
        stored = await self.repository.latest_playbook_day(rulebook.id, rulebook.version)
        if stored is None:
            return PlaybookToday(
                data_complete=False, data_note=FIRST_RUN_NOTE, rulebook=await self._ref(rulebook)
            )
        payload = PlaybookToday.model_validate(stored.payload)
        shown, today = stored.trading_date, now.astimezone(TAIPEI).date()
        latest = await self._newest_day(today)
        if latest is not None and shown < latest:
            waiting = stored.payload.get("waiting") or {}
            if waiting.get("latest") == latest.isoformat() and now < _deadline(latest):
                payload.data_note = _waiting_note(latest, waiting["missing"], shown, today)
            else:
                payload.data_note = COMPUTING_NOTE.format(
                    latest=month_day(latest), shown=month_day(shown)
                )
            payload.data_complete = False
        return payload

    # ------------------------------------------------------------------ one stock

    async def _prices(
        self, reader: _Reader, symbol: str, as_of: date, sessions: int
    ) -> tuple[PriceRows, MarketStockDay | EtfDay | None]:
        """The newest ``sessions`` of rows up to ``as_of``, and the last one with a quote."""
        if is_etf_symbol(symbol):
            found: list[Any] = await self.repository.list_etf_rows(
                [symbol], as_of=as_of, sessions=sessions
            )
            found = [row for row in found if row.trading_date <= as_of]
            calendar: list[date] = []
        else:
            calendar = (await reader.calendar(as_of))[-sessions:]
            found = await self.repository.list_market_stock_rows([symbol], calendar)
        found = sorted(found, key=lambda row: row.trading_date)
        rows = price_rows(
            [(r.trading_date, r.close, r.change, r.high, r.low) for r in found], calendar
        )
        return rows, found[-1] if found else None

    def _levels(
        self, symbol: str, rows: PriceRows, row: MarketFactorSnapshot | None, as_of: date
    ) -> PriceLevels | None:
        ex_date = None if row is None else row.metrics.get("next_ex_date")
        # The next session's reference price is not today's close when it is the ex-date.
        ex_tomorrow = (
            ex_date is not None
            and as_of < date.fromisoformat(ex_date) <= next_trading_day(as_of)
        )
        return price_levels(
            rows,
            etf=is_etf_symbol(symbol),
            limit_pct=price_limit_pct_for(symbol),
            show_limits=not ex_tomorrow,
        )

    async def for_symbol(
        self,
        raw_symbol: str,
        *,
        user_id: UUID | None = None,
        rulebook: Rulebook | None = None,
        as_of: date | None = None,
        now: datetime | None = None,
    ) -> PlaybookVerdict:
        """The verdict on one stock (active rulebook and newest published day unless given).
        Raises ``StockNotFound`` for a symbol nothing is stored about."""
        rulebook = rulebook or self.active
        symbol = await normalize_listed_symbol(self.repository, raw_symbol, include_etf=True)
        complete, note = True, None
        if as_of is None:
            current = await self._current(rulebook, now)
            if current is None:
                raise StockNotFound(symbol)
            reader, state, context = current
            as_of, complete, note = state.day, state.current, state.note
        else:
            reader = _Reader(self.repository)
            context = await self._context(reader, rulebook, as_of)
        etf = is_etf_symbol(symbol)
        rows, quoted = await self._prices(reader, symbol, as_of, LEVEL_SESSIONS)
        row = context.rows.get(symbol)
        source = row or quoted
        if source is None:
            raise StockNotFound(symbol)
        name, market = source.name, source.market
        levels = self._levels(symbol, rows, row, as_of)
        halted_on = None
        if quoted is not None and quoted.trading_date < as_of:
            halted_on = quoted.trading_date

        if etf:
            result = _Assessment("not_listed", "ETF 只看大盤條件與價位", "選股名單不含 ETF。")
        else:
            result = _assess(context, symbol)
            if row is None and halted_on is not None:
                result.reason = (
                    f"最近沒有交易資料（可能停牌），最後一筆收盤是 {month_day(halted_on)}。"
                )
        primary = result.matches[0] if result.matches else None

        entry = self._entry_plan(context, symbol, result, etf)
        next_review = None if etf else next_entry_review(rulebook, context.reviews, as_of)

        sheet = FactSheet(as_of, rulebook.evidence_grades)
        add_market_facts(sheet, context.market)
        if not etf:
            await self._rank_facts(reader, context, symbol, primary, sheet)
            add_rule_facts(sheet, rulebook.setups)
            add_entry_facts(
                sheet,
                sessions_left=entry.sessions_left,
                valid_until=entry.valid_until,
                next_review=next_review,
            )
            if row is not None:
                add_stock_facts(
                    sheet,
                    metrics=row.metrics,
                    flags=row.flags,
                    margin_usage_pct=context.margin_usage.get(symbol),
                )
                if "disposition" in row.flags:
                    until = disposition_until(
                        await self.repository.active_risk_flags(
                            as_of_cutoff(as_of), [symbol], upcoming=True
                        ),
                        as_of,
                    )
                    add_disposition_facts(sheet, until)
                    self._date_disposition(result, until)
                add_context_facts(
                    sheet, row, context.rows.values(), min_turnover=rulebook.min_turnover
                )
        if levels is not None:
            add_price_facts(sheet, levels, quoted_on=halted_on)
        min_trades = rulebook.gate.min_trades
        if result.odds is not None:
            add_odds_facts(sheet, "odds", result.odds, min_trades=min_trades)
        if result.odds_ignored is not None:
            add_odds_facts(
                sheet, "odds_ignored", result.odds_ignored, min_trades=min_trades, by_year=True
            )
        if result.odds is not None or result.odds_ignored is not None:
            add_designed_on_fact(sheet, rulebook.designed_on)
        shown = []
        if levels is not None:
            shown = reference_levels(
                levels,
                rulebook=rulebook,
                odds=result.odds,
                etf=etf,
                close_note=f"{month_day(halted_on)} 的收盤，之後沒有成交" if halted_on else "",
            )
            for level in shown:
                if level.key == "typical_deep_dip":
                    sheet.price("price.typical_deep_dip", level.label, level.price)

        holding = None
        if user_id is not None:
            stored = await self.repository.get_playbook_holding(user_id, symbol)
            if stored is not None:
                holding = await self._holding(
                    reader, rulebook, symbol, stored.entry_date, stored.cost_price, context
                )

        clashes = []
        if not etf and row is not None:
            timing = context.market.timing
            clashes = contradictions(
                as_of=as_of,
                listed_keep_top={
                    setup.key: setup.keep_top
                    for setup in rulebook.setups
                    if any(match.key == setup.key for match in result.matches)
                },
                rank_now={match.key: match.rank_now for match in result.matches},
                market_exposure=context.market.exposure,
                metrics=row.metrics,
                atr_pct=levels.atr14_pct if levels else None,
                sessions_left=entry.sessions_left,
                # All the confirming closes while the index has not crossed its line.
                market_days_needed=timing.days_needed if timing else None,
                next_review=next_review,
            )
        return PlaybookVerdict(
            symbol=symbol,
            name=name,
            market=market,
            as_of=as_of,
            review_date=context.review_date,
            data_complete=complete,
            data_note=note,
            rulebook=context.ref,
            setup=primary,
            also_matches=result.matches[1:],
            status=result.status,
            headline=result.headline,
            status_reason=result.reason,
            entry=entry,
            exits=self._exit_plan(context, symbol, result, rows, etf),
            avoid=result.avoid,
            levels=shown,
            contradictions=clashes,
            odds=result.odds,
            odds_if_market_ignored=result.odds_ignored,
            odds_state=result.odds_state,
            evidence_grade=result.grade,
            holding=holding,
            facts=sheet.facts,
            missing=sheet.missing,
        )

    @staticmethod
    def _date_disposition(result: _Assessment, until: date | None) -> None:
        """Adds the announced end to the avoid reason; the status stays as it was judged."""
        if until is None:
            return
        for reason in result.avoid:
            if reason.key == "disposition":
                reason.text += (
                    f"{disposition_until_text(until)}；"
                    "結束後要等下一次名單日重新判斷，不是隔天就能進場。"
                )
                reason.fact_ids = ["risk.disposition", "risk.disposition_until"]

    async def _rank_facts(
        self,
        reader: _Reader,
        context: _Context,
        symbol: str,
        primary: SetupMatch | None,
        sheet: FactSheet,
    ) -> None:
        for setup in context.rulebook.setups:
            for fact_id, label, ranks, day in (
                ("stock.rank", "名單日名次", context.ranks, context.review_date),
                ("stock.rank_now", "最新名次", context.ranks_now, context.snapshot_date),
            ):
                rank = ranks[setup.key].get(symbol)
                if rank is None:
                    continue
                sheet.add(
                    f"{fact_id}.{setup.key}",
                    f"{setup.label}{label}",
                    rank,
                    f"第 {rank} 名",
                    unit="名",
                    in_stats=fact_id == "stock.rank",
                    as_of=day,
                )
            if primary is not None and primary.key == setup.key:
                weeks = await self._weeks_on_list(reader, context, setup, symbol)
                unit = rules.list_unit(context.rulebook.entry)
                sheet.add("stock.weeks_on_list", "連續上榜", weeks, f"{weeks} {unit}", unit=unit)

    def _entry_plan(
        self, context: _Context, symbol: str, result: _Assessment, etf: bool
    ) -> EntryPlan:
        rulebook = context.rulebook
        if etf:
            return EntryPlan(
                conditions=[_market_condition(rulebook, context.market)],
                when_text="ETF 不在規則的進場範圍。",
            )
        valid_until = left = None
        if result.matches:
            remaining = rulebook.entry.valid_sessions - context.sessions_elapsed
            if remaining >= 0:
                left = remaining
                valid_until = sessions_ahead(context.as_of, remaining)
        return EntryPlan(
            conditions=_entry_conditions(context, symbol, result),
            when_text=rules.describe_entry(rulebook.entry),
            valid_until=valid_until,
            sessions_left=left,
        )

    def _exit_plan(
        self,
        context: _Context,
        symbol: str,
        result: _Assessment,
        rows: PriceRows,
        etf: bool,
    ) -> ExitPlan:
        if etf:
            return ExitPlan(conditions=[], when_text=ETF_HOLDING, next_review_text="")
        rulebook = context.rulebook
        by_key = {setup.key: setup for setup in rulebook.setups}
        setup = by_key[result.matches[0].key] if result.matches else None
        rank = None
        if setup is not None:
            rank = context.ranks_now[setup.key].get(symbol)
        adjusted = np.empty(0)
        if rows.dates:
            adjusted, _ = adjusted_levels(rows.close, daily_returns(rows.close, rows.change))
        position = _Position(context.market, symbol in context.rows, rank, adjusted)
        conditions = [
            _exit_condition(rule, [setup] if setup else rulebook.setups, position)
            for rule in rulebook.exits
            # A stock outside the list has no rank to drop from.
            if setup is not None or not isinstance(rule, RankDropExit)
        ]
        review = rules.describe_refresh(rulebook.entry)
        if context.review_date:
            review += f"；目前依 {month_day(context.review_date)} 的名單"
        return ExitPlan(
            conditions=conditions,
            when_text="任一條件成立，下一個交易日收盤賣出。",
            next_review_text=review + "。",
        )

    # ------------------------------------------------------------------ holdings

    async def holding_status(
        self,
        raw_symbol: str,
        entry_date: date,
        cost_price: float | None = None,
        *,
        now: datetime | None = None,
    ) -> HoldingVerdict | None:
        """What the active rules say about a holding; None while it cannot be judged."""
        symbol = await normalize_listed_symbol(self.repository, raw_symbol, include_etf=True)
        current = await self._current(self.active, now)
        if current is None:
            return None
        reader, _, context = current
        return await self._holding(reader, self.active, symbol, entry_date, cost_price, context)

    async def _current(
        self, rulebook: Rulebook, now: datetime | None = None
    ) -> tuple[_Reader, _DataState, _Context] | None:
        """``rulebook`` on the newest day that can be judged; None without data. Everything in
        it is shared between requests, except the reader's own repository."""
        now = now or self.clock()
        repo, local = self.repository, now.astimezone(TAIPEI)
        index = rules.market_index(self.active.market)
        stats = await repo.latest_playbook_stats(
            rulebook.id, rulebook.version, rules.spec_hash(rulebook)
        )
        key = (
            repo.cache_namespace,
            rulebook.id,
            rulebook.version,
            rules.spec_hash(rulebook),
            (await repo.market_data_version()).fingerprint,
            await repo.latest_market_factor_date(VERSION, None),
            None if index is None else await repo.latest_index_close_date(index),
            None if stats is None else (stats.batch, stats.computed_at),
            # Until the deadline a day without all its data is not shown.
            local.date(),
            local.hour < DEADLINE_HOUR,
        )

        async def load() -> tuple[_Memo, _DataState | None, _Context | None]:
            reader = _Reader(repo)
            state = await self._data_state(reader, now)
            context = None if state is None else await self._context(reader, rulebook, state.day)
            return reader.memo, state, context

        memo, state, context = await _current_cache.get_or_compute(key, load)
        if state is None or context is None:
            return None
        context = replace(context, ref=await self._ref(rulebook))
        return _Reader(repo, memo), state, context

    async def holding_item(self, holding: Holding) -> HoldingItem:
        return await self._holding_item(holding, await self._current(self.active))

    async def _holding_item(
        self, holding: Holding, current: tuple[_Reader, _DataState, _Context] | None
    ) -> HoldingItem:
        verdict = None
        if current is not None:
            reader, _, context = current
            verdict = await self._holding(
                reader,
                self.active,
                holding.symbol,
                holding.entry_date,
                holding.cost_price,
                context,
            )
        rows = await self.repository.search_market_stocks(holding.symbol, limit=1)
        if is_etf_symbol(holding.symbol):
            rows = await self.repository.search_etf_instruments(
                holding.symbol.split(".")[0], limit=20
            )
        name = next((r.name for r in rows if r.symbol == holding.symbol and r.name), None)
        return HoldingItem(
            symbol=holding.symbol,
            name=name or holding.symbol,
            entry_date=holding.entry_date,
            cost_price=holding.cost_price,
            holding=verdict,
        )

    async def holdings(self, user_id: UUID) -> HoldingsResponse:
        stored = await self.repository.list_playbook_holdings(user_id)
        if not stored:
            return HoldingsResponse(items=[])
        # The whole market's day, read once for all of them.
        current = await self._current(self.active)
        return HoldingsResponse(items=[await self._holding_item(item, current) for item in stored])

    async def _purchase_setup(
        self, reader: _Reader, context: _Context, symbol: str, entry_date: date
    ) -> tuple[RulebookSetup | None, str | None]:
        """The setup whose list the purchase followed, else why there is none."""
        rulebook = context.rulebook
        before = [
            day for day in entry_review_days(rulebook, context.reviews) if day < entry_date
        ]
        if not before:
            return None, UNKNOWN_PURCHASE
        found: list[tuple[int, int, RulebookSetup]] = []
        for index, setup in enumerate(rulebook.setups):
            ranks = await reader.review_ranks(rulebook, setup, before[-1])
            if ranks is None:
                return None, UNKNOWN_PURCHASE
            if ranks.get(symbol, setup.top_n + 1) <= setup.top_n:
                found.append((ranks[symbol], index, setup))
        if not found:
            return None, NOT_RULE_BOUGHT
        return min(found)[2], None

    async def _holding(
        self,
        reader: _Reader,
        rulebook: Rulebook,
        symbol: str,
        entry_date: date,
        cost_price: float | None,
        context: _Context,
    ) -> HoldingVerdict | None:
        as_of = context.as_of
        since = sum(1 for day in context.sessions if day >= entry_date)
        longest = max(
            [LEVEL_SESSIONS]
            + [rule.window for rule in rulebook.exits if isinstance(rule, MaBreakExit)]
        )
        rows, _ = await self._prices(reader, symbol, as_of, since + longest)
        if not rows.dates:
            return None
        etf = is_etf_symbol(symbol)
        if etf:
            setup, note = None, None  # the rules say nothing about it
        else:
            setup, note = await self._purchase_setup(reader, context, symbol, entry_date)
        applicable = [
            rule
            for rule in rulebook.exits
            if not etf and (setup is not None or not isinstance(rule, RankDropExit))
        ]
        setups = [setup] if setup else rulebook.setups

        returns = daily_returns(rows.close, rows.change)
        adjusted, _ = adjusted_levels(rows.close, returns)
        offset = len(rows.dates) - len(adjusted)
        early = bool(context.sessions) and entry_date < context.sessions[0]
        start = next((i for i, day in enumerate(rows.dates) if day >= entry_date), None)
        log = _ExitLog()
        clock, growth = start, 1.0
        # A review counts on the session it was known, as in the record.
        due = {known: day for day, known in review_known_on(context.sessions).items()}
        for i in range(start if start is not None else len(rows.dates), len(rows.dates)):
            day = rows.dates[i]
            if i > start:
                growth *= 1.0 + float(np.nan_to_num(returns[i]))
            rank, is_review = None, False
            if day in due and setup is not None:
                ranks = await reader.review_ranks(rulebook, setup, due[day])
                if ranks is not None:
                    rank, is_review = ranks.get(symbol), True
            if any(
                rules.restarts_clock(
                    rule, is_review_day=is_review, rank=rank, top_n=setup.top_n
                )
                for rule in applicable
                if setup is not None
            ):
                clock = i
            exit_context = rules.ExitContext(
                exposure=context.exposure_on(day),
                is_review_day=is_review,
                rank=rank,
                keep_top=max(item.keep_top for item in setups),
                sessions_held=i - clock,
                return_pct=(growth - 1) * 100,
                levels=adjusted[: max(i - offset + 1, 0)],
            )
            for rule in applicable:
                if not (early and isinstance(rule, TakeProfitExit)):
                    log.add(rule, day, exit_context)

        held = None if start is None else len(rows.dates) - 1 - clock
        return_pct = None if start is None or early else round((growth - 1) * 100, 2)
        ranked = symbol in context.rows
        rank_now = None
        if setup is not None:
            rank_now = context.ranks_now[setup.key].get(symbol)
        position = _Position(
            context.market, ranked, rank_now, adjusted, held, return_pct, early_purchase=early
        )
        conditions = [
            _exit_condition(rule, setups, position, log.since.get(rule.kind))
            for rule in applicable
        ]
        now_true = [rule for rule in applicable if rule.kind in log.since]
        triggered = [
            TriggeredExit(
                key=rule.kind,
                label=_EXIT_LABELS[rule.kind],
                trigger_date=log.since[rule.kind],
                text=f"{rules.describe_exit(rule, setups)}"
                "規則的做法是下一個交易日收盤賣出。",
            )
            for rule in now_true
        ]
        pnl = None
        if cost_price:
            pnl = round((float(rows.close[-1]) / cost_price - 1) * 100, 2)

        def named(items: Sequence[ExitRule], days: dict[str, date]) -> str:
            return "、".join(
                f"{_EXIT_LABELS[rule.kind]}（{month_day(days[rule.kind])}）" for rule in items
            )

        notes = [note, EARLY_PURCHASE if early and not etf else None]
        if any(not _partial(rule) for rule in now_true):
            status, headline = "exit", named(now_true, log.since)
        else:
            if now_true:  # a part to sell, the rest stays under the other exits
                watch = f"已符合先賣出一部分的條件：{named(now_true, log.since)}。"
            else:
                watch = self._watch(applicable, setups, position)
            status = "watch" if watch else "hold"
            headline = watch or ("規則沒有意見。" if etf else "目前沒有出場條件成立。")
            cleared = [rule for rule in applicable if rule.kind in log.past]
            if cleared:
                notes.append(
                    f"規則先前已出場：{named(cleared, log.past)}。之後條件已解除，"
                    "這裡看的是目前的狀況。"
                )
        if etf:
            notes.append(ETF_HOLDING)
        if start is None:
            headline = "還沒有買進日之後的收盤資料。"
            notes = [note or "買進日之後還沒有收盤資料。"]
        return HoldingVerdict(
            status=status,
            headline=headline,
            entry_date=entry_date,
            cost_price=cost_price,
            pnl_pct=pnl,
            return_pct=return_pct,
            conditions=conditions,
            triggered=triggered,
            rule_bought=setup is not None,
            note="".join(item for item in notes if item) or None,
        )

    @staticmethod
    def _watch(
        applicable: Sequence[ExitRule], setups: Sequence[RulebookSetup], position: _Position
    ) -> str | None:
        """The first exit that is close, in words; None when none is. The word for the state
        (留意) is not repeated: screens show it beside the sentence."""
        for rule in applicable:
            match rule:
                case MarketOffExit():
                    timing = position.market.timing
                    if (
                        timing
                        and timing.streak_days
                        and position.market.exposure is not None
                        and position.market.exposure > 0
                    ):
                        return (
                            f"大盤已連續 {timing.streak_days} 日跌破均線，"
                            f"再 {timing.days_needed} 日轉為空手。"
                        )
                case RankDropExit():
                    keep_top = max(setup.keep_top for setup in setups)
                    if not position.ranked:
                        continue
                    if position.rank is None:
                        return "最新已沒有名次，檢查日仍如此就符合出場條件。"
                    if position.rank > keep_top:
                        return (
                            f"最新名次第 {position.rank}，已在前 {keep_top} 名之外，"
                            "檢查日仍如此就符合出場條件。"
                        )
                    if position.rank > keep_top * WATCH_RANK_SHARE:
                        return f"名次第 {position.rank}，掉出前 {keep_top} 名就符合出場條件。"
                case TimeStopExit():
                    if position.sessions_held is not None:
                        left = rule.sessions - position.sessions_held
                        if left <= WATCH_SESSIONS_LEFT:
                            return f"再 {left} 個交易日持有到期。"
                case TakeProfitExit():
                    gained = position.return_pct
                    if gained is not None and gained >= rule.pct * WATCH_TARGET_SHARE:
                        return f"已比買進價高 {gained:.1f}%，接近停利條件。"
                case MaBreakExit():
                    if len(position.levels) >= rule.window:
                        recent = position.levels[-rule.window :]
                        line = float(recent.mean())
                        if 0 <= (float(recent[-1]) / line - 1) * 100 <= WATCH_LINE_PCT:
                            return f"收盤接近 {rule.window} 日均線（{price_text(line)}）。"
        return None

    # ------------------------------------------------------------------ rules

    async def rules(self) -> RulesResponse:
        views = []
        for rulebook in self.rulebooks:
            stats = await self.repository.latest_playbook_stats(
                rulebook.id, rulebook.version, rules.spec_hash(rulebook)
            )
            views.append(
                RulebookView(
                    **(await self._ref(rulebook)).model_dump(),
                    status=rulebook.status,
                    setups=[
                        RulebookSetupView(key=s.key, label=s.label) for s in rulebook.setups
                    ],
                    plain_text=rules.describe_rulebook(rulebook),
                    odds_by_setup=stats.setups if stats else {},
                )
            )
        return RulesResponse(active_id=self.active.id, rulebooks=views, disclaimer=DISCLAIMER)
