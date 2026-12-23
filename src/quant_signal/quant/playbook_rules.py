"""The playbook's rule engine: load the rulebooks and evaluate and describe each rule kind.

Pure apart from reading the packaged ``rulebooks/*.json``. Every kind has two halves here, how
it is computed and how it is said; the Chinese rule text shown anywhere comes from the
``describe_*`` functions only, so it cannot drift from the parameters. A new kind means a model
in ``domain/playbook.py`` plus a branch here; callers do not change. Percentages are percent.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from importlib import resources
from importlib.resources.abc import Traversable
from typing import assert_never

import numpy as np

from quant_signal.domain.playbook import (
    AlwaysMarket,
    AvoidRule,
    DispositionAvoid,
    EntryRule,
    ExitRule,
    MaBreakExit,
    MarginCrowdedWeakAvoid,
    MarketCode,
    MarketOffExit,
    MarketRule,
    QuarterLineMarket,
    RankDropExit,
    Rulebook,
    RulebookSetup,
    TakeProfitExit,
    TimeStopExit,
    TwoLinesMarket,
)
from quant_signal.quant.market_timing import holding_by_session

# Revenue of the previous month is due on this day; "revenue_day" reviews come after it.
REVENUE_DEADLINE_DAY = 10

_INDEX_NAMES = {"TW": "加權指數", "TWO": "櫃買指數"}
_LINE_NAMES = {20: "月線", 60: "季線", 120: "半年線", 240: "年線"}
# Text-only fields, and the ones that do not change a computed number (see ``spec_hash``).
_NOT_COMPUTED = {
    "id",
    "version",
    "status",
    "label",
    "active_since",
    "stats_checked",
    "evidence_grades",
}


class RulebookError(ValueError):
    """A rulebook that cannot be used."""


# --------------------------------------------------------------------------- loading


def parse_rulebook(text: str, presets: Collection[str], *, source: str = "rulebook") -> Rulebook:
    """Validate one rulebook. ``presets`` are the screener preset keys that exist."""
    try:
        rulebook = Rulebook.model_validate(json.loads(text))
    except ValueError as error:  # bad JSON and pydantic's ValidationError
        raise RulebookError(f"{source}: {error}") from error
    for setup in rulebook.setups:
        if setup.preset not in presets:
            raise RulebookError(f"{source}: unknown preset {setup.preset!r}")
    return rulebook


def load_rulebooks(
    presets: Collection[str], directory: Traversable | None = None
) -> list[Rulebook]:
    """Every rulebook (the packaged ones unless ``directory`` is given), ordered by id and
    version. Exactly one must be active."""
    if directory is None:
        directory = resources.files("quant_signal").joinpath("rulebooks")
    found = [
        parse_rulebook(entry.read_text(encoding="utf-8"), presets, source=entry.name)
        for entry in sorted(directory.iterdir(), key=lambda item: item.name)
        if entry.name.endswith(".json")
    ]
    keys = [(rulebook.id, rulebook.version) for rulebook in found]
    if len(keys) != len(set(keys)):
        raise RulebookError("two rulebooks have the same id and version")
    active = [rulebook.id for rulebook in found if rulebook.status == "active"]
    if len(active) != 1:
        raise RulebookError(f"exactly one rulebook must be active, found {len(active)}: {active}")
    return sorted(found, key=lambda rulebook: (rulebook.id, rulebook.version))


def active_rulebook(rulebooks: Sequence[Rulebook]) -> Rulebook:
    return next(rulebook for rulebook in rulebooks if rulebook.status == "active")


def spec_hash(rulebook: Rulebook) -> str:
    """SHA-256 of what changes a computed result. Labels, status and the order of setups,
    exits and avoid rules do not."""
    spec = rulebook.model_dump(mode="json", exclude=_NOT_COMPUTED)
    for setup in spec["setups"]:
        del setup["label"]
    spec["setups"].sort(key=lambda setup: setup["key"])
    for name in ("exits", "avoid"):
        spec[name].sort(key=lambda rule: rule["kind"])
    canonical = json.dumps(spec, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


# --------------------------------------------------------------------------- market


def market_index(rule: MarketRule) -> MarketCode | None:
    """Whose index closes the rule reads; None when it reads none."""
    return None if isinstance(rule, AlwaysMarket) else rule.index


def min_history(rule: MarketRule) -> int:
    """Sessions of index closes needed before the rule can have confirmed anything."""
    match rule:
        case QuarterLineMarket():
            return rule.window + rule.confirm - 1
        case TwoLinesMarket():
            return max(rule.windows) + rule.confirm - 1
        case AlwaysMarket():
            return 0
        case _:
            assert_never(rule)


def exposure_by_session(rule: MarketRule, levels: Sequence[float] | np.ndarray) -> np.ndarray:
    """The share to hold (0 to 1) after each close of ``levels``, the closes of
    ``market_index(rule)`` oldest first (for ``always`` only their number matters). Each value
    uses no later session. Before ``min_history`` sessions the share is the starting one (full):
    callers that must not guess check the length."""
    match rule:
        case QuarterLineMarket():
            return holding_by_session(levels, rule.window, rule.confirm).astype(float)
        case TwoLinesMarket():
            above = sum(
                holding_by_session(levels, window, rule.confirm).astype(int)
                for window in rule.windows
            )
            return np.asarray(rule.levels, dtype=float)[above]
        case AlwaysMarket():
            return np.ones(len(levels))
        case _:
            assert_never(rule)


def _line(window: int) -> str:
    name = _LINE_NAMES.get(window)
    return f"{window} 日均線（{name}）" if name else f"{window} 日均線"


def describe_market(rule: MarketRule) -> str:
    """When new entries are allowed. Selling on a weak market is an exit rule, not this one."""
    match rule:
        case QuarterLineMarket():
            index = _INDEX_NAMES[rule.index]
            return (
                f"{index}收盤連續 {rule.confirm} 日站上 {_line(rule.window)}才進新股票；"
                f"連續 {rule.confirm} 日跌破就轉為空手，不進新股票。"
            )
        case TwoLinesMarket():
            index = _INDEX_NAMES[rule.index]
            lines = "與".join(_line(window) for window in rule.windows)
            none, one, both = (f"{level * 100:g}%" for level in rule.levels)
            return (
                f"{index}的 {lines}各自判斷，收盤連續 {rule.confirm} 日站上或跌破才翻轉；"
                f"兩條都站上時持股 {both}，一條時 {one}，都沒有時 {none}。"
            )
        case AlwaysMarket():
            return "不看大盤，隨時可以進新股票。"
        case _:
            assert_never(rule)


# --------------------------------------------------------------------------- entry


def is_entry_review(entry: EntryRule, day: date, previous_review: date | None) -> bool:
    """Whether the weekly review on ``day`` opens new entries. ``previous_review`` is the
    review day before it (None: not known, e.g. at the start of the stored history; then the
    Friday before decides, so a history that starts late in a month opens nothing by guess)."""
    match entry.trigger:
        case "weekly_review":
            return True
        case "revenue_day":
            if day.day <= REVENUE_DEADLINE_DAY:
                return False
            if previous_review is None:
                previous_review = day - timedelta(days=day.weekday() + 3)
            return (previous_review.year, previous_review.month) != (
                day.year,
                day.month,
            ) or previous_review.day <= REVENUE_DEADLINE_DAY
        case _:
            assert_never(entry.trigger)


def describe_entry(entry: EntryRule) -> str:
    match entry.trigger:
        case "weekly_review":
            when = "每週最後一個交易日檢查名單"
        case "revenue_day":
            when = f"每月 {REVENUE_DEADLINE_DAY} 日後的第一個週檢查日（營收公布後）檢查名單"
        case _:
            assert_never(entry.trigger)
    return (
        f"{when}，名單 {entry.valid_sessions} 個交易日內有效；"
        "有效期內第一次符合進場條件時，規則的做法是在下一個交易日收盤買。"
    )


def describe_refresh(entry: EntryRule) -> str:
    """How often the list changes."""
    match entry.trigger:
        case "weekly_review":
            return "名單每週最後一個交易日收盤後更新"
        case "revenue_day":
            return f"名單每月更新一次（{REVENUE_DEADLINE_DAY} 日後的第一個週檢查日收盤後）"
        case _:
            assert_never(entry.trigger)


def list_unit(entry: EntryRule) -> str:
    """How long one list stands, as the unit of "listed N in a row"."""
    match entry.trigger:
        case "weekly_review":
            return "週"
        case "revenue_day":
            return "個月"
        case _:
            assert_never(entry.trigger)


def describe_listed(entry: EntryRule, count: int) -> str:
    """``count``: lists in a row with the stock in them, the current one included."""
    if count > 1:
        return f"連續上榜 {count} {list_unit(entry)}（未測試過預測力）"
    return "本週新上榜" if entry.trigger == "weekly_review" else "本月新上榜"


def describe_setup(setup: RulebookSetup) -> str:
    return f"{setup.label}名單取前 {setup.top_n} 名。"


# --------------------------------------------------------------------------- exits


@dataclass(frozen=True)
class ExitContext:
    """What is known after one close about one open trade."""

    exposure: float  # of the market rule
    is_review_day: bool
    rank: int | None  # on this review day; None: not ranked
    keep_top: int  # of the trade's setup
    # Sessions since the entry close (0 on the entry day); a restarted clock counts from there.
    sessions_held: int
    return_pct: float  # adjusted, gross, from the entry close
    # The stock's adjusted closes up to today, oldest first (only ``ma_break`` reads them).
    levels: Sequence[float] | np.ndarray = ()
    partial_taken: bool = False


@dataclass(frozen=True)
class ExitSignal:
    """Sell at the next session's close."""

    kind: str
    fraction: float  # of the original position; 1 closes the trade


def exit_holds(rule: ExitRule, context: ExitContext) -> bool:
    match rule:
        case MarketOffExit():
            return context.exposure <= 0
        case RankDropExit():
            return context.is_review_day and (
                context.rank is None or context.rank > context.keep_top
            )
        case TimeStopExit():
            # Signalled a session early, so the sale is ``sessions`` sessions after the entry.
            return context.sessions_held + 1 >= rule.sessions
        case TakeProfitExit():
            if rule.fraction < 1 and context.partial_taken:
                return False
            return context.return_pct >= rule.pct - 1e-9
        case MaBreakExit():
            if rule.only_when_market_off and context.exposure > 0:
                return False
            if len(context.levels) < rule.window:
                return False
            recent = np.asarray(context.levels[-rule.window :], dtype=float)
            return bool(recent[-1] < recent.mean())
        case _:
            assert_never(rule)


def exit_signal(rules: Sequence[ExitRule], context: ExitContext) -> ExitSignal | None:
    """What to do after this close. A rule that closes the trade wins over a partial sale;
    among several, the first in the rulebook."""
    partial: ExitSignal | None = None
    for rule in rules:
        if not exit_holds(rule, context):
            continue
        fraction = rule.fraction if isinstance(rule, TakeProfitExit) else 1.0
        if fraction >= 1:
            return ExitSignal(rule.kind, 1.0)
        partial = partial or ExitSignal(rule.kind, fraction)
    return partial


def restarts_clock(
    rule: ExitRule, *, is_review_day: bool, rank: int | None, top_n: int
) -> bool:
    """Whether a held stock that is listed again restarts this rule's holding time."""
    return (
        isinstance(rule, TimeStopExit)
        and rule.restart_on_relist
        and is_review_day
        and rank is not None
        and rank <= top_n
    )


def _share(fraction: float) -> str:
    return "一半" if fraction == 0.5 else f" {fraction * 100:g}%"


def describe_exit(rule: ExitRule, setups: Sequence[RulebookSetup]) -> str:
    """The condition of one exit; ``setups`` are those it is said about."""
    match rule:
        case MarketOffExit():
            return "大盤規則轉為空手。"
        case RankDropExit():
            limits = {setup.keep_top for setup in setups}
            if len(limits) == 1:
                return f"週檢查日名次掉出前 {limits.pop()} 名，或失去名次。"
            each = "、".join(f"{setup.label}前 {setup.keep_top} 名" for setup in setups)
            return f"週檢查日名次掉出名單（{each}），或失去名次。"
        case TimeStopExit():
            restart = "；期間重新上榜就重新起算" if rule.restart_on_relist else ""
            return f"買進後抱滿 {rule.sessions} 個交易日{restart}。"
        case TakeProfitExit():
            rise = f"收盤比買進價高出 {rule.pct:g}% 以上"
            if rule.fraction < 1:
                return f"{rise}，先賣出{_share(rule.fraction)}（只做一次），其餘照其他出場條件。"
            return f"{rise}，全部賣出。"
        case MaBreakExit():
            during = "大盤轉為空手期間，" if rule.only_when_market_off else ""
            return f"{during}收盤跌破自己的 {_line(rule.window)}。"
        case _:
            assert_never(rule)


# --------------------------------------------------------------------------- avoid


def margin_crowded_weak(
    rule: MarginCrowdedWeakAvoid,
    usage_pct: Mapping[str, float | None],
    ret_60d_pct: Mapping[str, float | None],
) -> dict[str, bool | None]:
    """For each stock of one day's liquid universe (the keys of ``usage_pct``): whether its
    margin usage is among the highest and its 60-day return among the lowest. None (unknown)
    when either input is missing."""

    def sorted_known(values: Mapping[str, float | None]) -> np.ndarray:
        known = [values.get(symbol) for symbol in usage_pct]
        return np.sort(np.array([value for value in known if value is not None], dtype=float))

    usages, returns = sorted_known(usage_pct), sorted_known(ret_60d_pct)
    result: dict[str, bool | None] = {}
    for symbol, usage in usage_pct.items():
        ret = ret_60d_pct.get(symbol)
        if usage is None or ret is None:
            result[symbol] = None
            continue
        higher = len(usages) - np.searchsorted(usages, usage, side="right")
        lower = np.searchsorted(returns, ret, side="left")
        result[symbol] = bool(
            higher < len(usages) * rule.usage_top_pct / 100
            and lower < len(returns) * rule.ret_60d_bottom_pct / 100
        )
    return result


def avoid_holds(
    rule: AvoidRule, *, flags: Collection[str], crowded_weak: bool | None
) -> bool | None:
    """Whether one stock is to be avoided; None when it cannot be told (never a reason to
    avoid). ``crowded_weak`` is the stock's ``margin_crowded_weak`` result."""
    match rule:
        case DispositionAvoid():
            return "disposition" in flags
        case MarginCrowdedWeakAvoid():
            return crowded_weak
        case _:
            assert_never(rule)


def describe_avoid(rule: AvoidRule) -> str:
    match rule:
        case DispositionAvoid():
            return "處置股不進場。"
        case MarginCrowdedWeakAvoid():
            return (
                f"估計融資使用率在當日流動股前 {rule.usage_top_pct:g}%、"
                f"且近 60 日報酬在後 {rule.ret_60d_bottom_pct:g}% 的股票不進場。"
            )
        case _:
            assert_never(rule)


# --------------------------------------------------------------------------- the whole text


def _money(amount: float) -> str:
    if amount >= 100_000_000:
        return f"{amount / 100_000_000:g} 億元"
    return f"{amount / 10_000:,.0f} 萬元"


def describe_rulebook(rulebook: Rulebook) -> list[str]:
    """The rules in plain words, one sentence group per line."""
    lines = [f"大盤：{describe_market(rulebook.market)}"]
    if rulebook.min_turnover > 0:
        lines.append(f"股票範圍：近 20 日均成交值達 {_money(rulebook.min_turnover)}以上。")
    lines += [f"名單：{describe_setup(setup)}" for setup in rulebook.setups]
    lines.append(f"進場：{describe_entry(rulebook.entry)}")
    lines += [
        f"出場（任一成立，下一個交易日收盤賣）：{describe_exit(rule, rulebook.setups)}"
        for rule in rulebook.exits
    ]
    if not isinstance(rulebook.market, AlwaysMarket) and not any(
        isinstance(rule, MarketOffExit) for rule in rulebook.exits
    ):
        lines.append("大盤轉弱只停止進新股票，已持有的不因此賣出。")
    lines += [f"避開：{describe_avoid(rule)}" for rule in rulebook.avoid]
    cost = rulebook.cost
    lines.append(f"成本：買進 {cost.buy_pct:g}%、賣出 {cost.sell_pct:g}%，歷史成績已扣除。")
    return lines
