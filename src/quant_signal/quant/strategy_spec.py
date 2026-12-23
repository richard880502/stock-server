"""Pure validation and canonicalisation of a machine-written stock-screening strategy.

An AI assistant proposes a strategy as plain JSON. Nothing runs until this module has checked it
and turned it into a canonical form, so the same rules always produce the same fingerprint. No
I/O, no database, no pydantic: standard library only. Every error message is written for an
ordinary investor and names the field it is complaining about.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

__all__ = [
    "HOLD_CHOICES",
    "MAX_FILTERS",
    "MAX_INDUSTRIES",
    "MAX_NAME",
    "MAX_RATIONALE",
    "MAX_TOP",
    "MIN_TOP",
    "CONFIRM_RANGE",
    "DEFAULT_CONFIRM",
    "DEFAULT_WINDOW",
    "DefensiveRule",
    "MARKET_FILTER_KINDS",
    "UNIVERSES",
    "WINDOW_RANGE",
    "MarketFilter",
    "SpecFilter",
    "StrategySpec",
    "parse_strategy",
]

HOLD_CHOICES = (5, 20, 60)
# Version of how ``market_filter`` is evaluated, part of the fingerprint so that a result of the
# old rules is never answered for a new submission. 1: above the average of the liquid-stock
# series on every confirming session. 2: the market card's rule with memory on the TAIEX closes.
MARKET_RULE_VERSION = 2
MIN_TOP, MAX_TOP = 5, 50
MAX_FILTERS = 8
MAX_INDUSTRIES = 8
MAX_NAME = 40
MAX_RATIONALE = 500
DEFAULT_TOP = 20
DEFAULT_HOLD = 20
DEFAULT_ORDER = "desc"
ORDERS = ("desc", "asc")
# Which stocks the list is picked from; "tech" is defined by industry in the application layer.
UNIVERSES = ("all", "tech", "non_tech")
DEFAULT_UNIVERSE = "all"
MARKET_FILTER_KINDS = ("index_above_ma",)
WINDOW_RANGE = (20, 120)
CONFIRM_RANGE = (1, 10)
DEFAULT_WINDOW = 60
DEFAULT_CONFIRM = 3
TOP_LEVEL_KEYS = frozenset(
    {
        "name",
        "filters",
        "sort",
        "order",
        "top_n",
        "hold_sessions",
        "rationale",
        "universe",
        "industries",
        "market_filter",
    }
)


@dataclass(frozen=True)
class SpecFilter:
    """One screening condition: a numeric range, or an exact value for a boolean metric."""

    key: str
    min: float | None = None
    max: float | None = None
    equals: bool | None = None


@dataclass(frozen=True)
class DefensiveRule:
    """The second list held while the market filter is off."""

    filters: tuple[SpecFilter, ...]
    sort: str
    order: str
    top_n: int
    universe: str = DEFAULT_UNIVERSE


@dataclass(frozen=True)
class MarketFilter:
    """Hold the list only while the market has closed above its moving average; otherwise hold
    ``otherwise``'s list, or cash when there is none."""

    kind: str
    window: int
    confirm: int
    otherwise: DefensiveRule | None = None


@dataclass(frozen=True)
class StrategySpec:
    """A checked strategy, ready to be turned into a fingerprint and handed to the backtest."""

    name: str
    filters: tuple[SpecFilter, ...]
    sort: str
    order: str
    top_n: int
    hold_sessions: int
    rationale: str
    universe: str = DEFAULT_UNIVERSE
    market_filter: MarketFilter | None = None
    industries: tuple[str, ...] = ()  # sorted official industry names; empty: any

    def canonical(self) -> dict[str, object]:
        """A plain JSON-able dict: filters sorted by key, empty fields left out."""
        filters = _canonical_filters(self.filters)
        body: dict[str, object] = {
            "name": self.name,
            "filters": filters,
            "sort": self.sort,
            "order": self.order,
            "top_n": self.top_n,
            "hold_sessions": self.hold_sessions,
            "rationale": self.rationale,
        }
        # Left out at their defaults, so strategies stored before these fields existed keep
        # their fingerprints.
        if self.universe != DEFAULT_UNIVERSE:
            body["universe"] = self.universe
        if self.industries:
            body["industries"] = sorted(self.industries)
        if self.market_filter is not None:
            body["market_filter"] = {
                "kind": self.market_filter.kind,
                "window": self.market_filter.window,
                "confirm": self.market_filter.confirm,
            }
            other = self.market_filter.otherwise
            if other is not None:
                second: dict[str, object] = {
                    "filters": _canonical_filters(other.filters),
                    "sort": other.sort,
                    "order": other.order,
                    "top_n": other.top_n,
                }
                if other.universe != DEFAULT_UNIVERSE:
                    second["universe"] = other.universe
                body["market_filter"]["otherwise"] = second  # type: ignore[index]
        return body

    def fingerprint(self) -> str:
        """sha256 of the rules only: the same conditions always give the same fingerprint."""
        body = self.canonical()
        body.pop("name")
        body.pop("rationale")
        if self.market_filter is not None:
            body["market_rule"] = MARKET_RULE_VERSION
        payload = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _canonical_filters(items: tuple[SpecFilter, ...]) -> list[dict[str, object]]:
    filters: list[dict[str, object]] = []
    for item in sorted(items, key=lambda entry: entry.key):
        one: dict[str, object] = {"key": item.key}
        if item.min is not None:
            one["min"] = item.min
        if item.max is not None:
            one["max"] = item.max
        if item.equals is not None:
            one["equals"] = item.equals
        filters.append(one)
    return filters


def parse_strategy(
    raw: object,
    *,
    numeric_keys: frozenset[str],
    bool_keys: frozenset[str],
    sort_keys: frozenset[str],
    industry_names: frozenset[str] | None = None,
) -> tuple[StrategySpec | None, list[str]]:
    """Check a proposed strategy and report every problem at once.

    Returns ``(spec, [])`` when the proposal is usable, otherwise ``(None, errors)`` with one
    Traditional Chinese message per problem found. ``industry_names`` are the industries known
    today; when None (re-reading a stored strategy) the names are not checked against them.
    """
    errors: list[str] = []
    if not isinstance(raw, dict):
        return None, ["策略內容必須是物件（dict）"]

    for key in raw:
        if key not in TOP_LEVEL_KEYS:
            errors.append(f"不認得的欄位：{key}")

    name = _parse_name(raw.get("name"), "name" in raw, errors)
    filters = _parse_filters(raw.get("filters"), numeric_keys, bool_keys, errors)
    sort = _parse_sort(raw.get("sort"), "sort" in raw, sort_keys, errors)
    order = _parse_order(raw.get("order"), errors)
    top_n = _parse_top(raw.get("top_n"), errors)
    hold = _parse_hold(raw.get("hold_sessions"), errors)
    rationale = _parse_rationale(raw.get("rationale"), errors)
    universe = _parse_universe(raw.get("universe"), errors)
    industries = _parse_industries(raw.get("industries"), industry_names, errors)
    market_filter = _parse_market_filter(
        raw.get("market_filter"), numeric_keys, bool_keys, sort_keys, errors
    )

    if errors:
        return None, errors
    spec = StrategySpec(
        name=name,
        filters=filters,
        sort=sort,
        order=order,
        top_n=top_n,
        hold_sessions=hold,
        rationale=rationale,
        universe=universe,
        market_filter=market_filter,
        industries=industries,
    )
    return spec, []


def _parse_name(value: object, present: bool, errors: list[str]) -> str:
    """The strategy name: a non-empty string of at most MAX_NAME characters."""
    if not present:
        errors.append("缺少 name")
        return ""
    if not isinstance(value, str):
        errors.append("name 必須是文字")
        return ""
    text = value.strip()
    if not text:
        errors.append("name 不可為空")
        return ""
    if len(text) > MAX_NAME:
        errors.append(f"name 長度不可超過 {MAX_NAME} 字")
        return ""
    return text


def _parse_sort(value: object, present: bool, sort_keys: frozenset[str], errors: list[str]) -> str:
    """The metric the shortlist is ordered by; it must be one of the allowed metrics."""
    if not present:
        errors.append("缺少 sort")
        return ""
    if not isinstance(value, str):
        errors.append("sort 必須是文字")
        return ""
    text = value.strip()
    if text not in sort_keys:
        errors.append(f"sort 不在允許的排序欄位中：{text}")
        return ""
    return text


def _parse_order(value: object, errors: list[str]) -> str:
    """Descending by default; only "desc" and "asc" are accepted."""
    if value is None:
        return DEFAULT_ORDER
    if not isinstance(value, str) or value.strip() not in ORDERS:
        errors.append("order 只能是 desc 或 asc")
        return DEFAULT_ORDER
    return value.strip()


def _parse_top(value: object, errors: list[str]) -> int:
    """How many names to keep: a plain integer between MIN_TOP and MAX_TOP."""
    if value is None:
        return DEFAULT_TOP
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append("top_n 必須是整數")
        return DEFAULT_TOP
    if not MIN_TOP <= value <= MAX_TOP:
        errors.append(f"top_n 必須介於 {MIN_TOP} 到 {MAX_TOP}")
        return DEFAULT_TOP
    return value


def _parse_hold(value: object, errors: list[str]) -> int:
    """How many sessions to hold: one of HOLD_CHOICES."""
    if value is None:
        return DEFAULT_HOLD
    allowed = "、".join(str(choice) for choice in HOLD_CHOICES)
    if isinstance(value, bool) or not isinstance(value, int) or value not in HOLD_CHOICES:
        errors.append(f"hold_sessions 只能是 {allowed}")
        return DEFAULT_HOLD
    return value


def _parse_rationale(value: object, errors: list[str]) -> str:
    """The AI's stated reasoning: optional text, trimmed and cut to MAX_RATIONALE characters."""
    if value is None:
        return ""
    if not isinstance(value, str):
        errors.append("rationale 必須是文字")
        return ""
    return value.strip()[:MAX_RATIONALE]


def _parse_universe(value: object, errors: list[str]) -> str:
    """Which stocks to pick from; the whole market by default."""
    if value is None:
        return DEFAULT_UNIVERSE
    if not isinstance(value, str) or value.strip() not in UNIVERSES:
        errors.append("universe 只能是 all（全市場）、tech（科技股）或 non_tech（非科技股）")
        return DEFAULT_UNIVERSE
    return value.strip()


def _parse_industries(
    value: object, known: frozenset[str] | None, errors: list[str]
) -> tuple[str, ...]:
    """The industries the list is limited to (none: no limit), as a sorted tuple."""
    if value is None:
        return ()
    if not isinstance(value, list):
        errors.append("industries 必須是清單")
        return ()
    if len(value) > MAX_INDUSTRIES:
        errors.append(f"industries 最多 {MAX_INDUSTRIES} 個")
        return ()
    if not all(isinstance(item, str) and item.strip() for item in value):
        errors.append("industries 的每一項都必須是產業別名稱")
        return ()
    names = [item.strip() for item in value]
    if len(set(names)) != len(names):
        errors.append("industries 的產業別不可重複")
        return ()
    if names and known is not None:
        unknown = [name for name in names if name not in known]
        if not known:
            errors.append("目前沒有產業分類資料，無法限定產業")
        elif unknown:
            errors.append(
                f"industries 只能填官方產業別名稱：{'、'.join(sorted(known))}"
                f"（不認得：{'、'.join(unknown)}）"
            )
    return tuple(sorted(names))


def _parse_market_filter(
    value: object,
    numeric_keys: frozenset[str],
    bool_keys: frozenset[str],
    sort_keys: frozenset[str],
    errors: list[str],
) -> MarketFilter | None:
    """The market-timing rule, or None when the strategy is always invested."""
    if value is None:
        return None
    if not isinstance(value, dict):
        errors.append("market_filter 必須是物件，不需要擇時就省略")
        return None
    for field in value:
        if field not in ("kind", "window", "confirm", "otherwise"):
            errors.append(f"market_filter 有不認得的欄位：{field}")
    kind = value.get("kind")
    if not isinstance(kind, str) or kind.strip() not in MARKET_FILTER_KINDS:
        errors.append("market_filter 的 kind 只能是 index_above_ma（大盤站上均線才持股）")
    window = _parse_range(
        value.get("window"), "window（均線天數）", WINDOW_RANGE, DEFAULT_WINDOW, errors
    )
    confirm = _parse_range(
        value.get("confirm"), "confirm（連續天數）", CONFIRM_RANGE, DEFAULT_CONFIRM, errors
    )
    otherwise = _parse_otherwise(
        value.get("otherwise"), numeric_keys, bool_keys, sort_keys, errors
    )
    return MarketFilter(
        kind="index_above_ma", window=window, confirm=confirm, otherwise=otherwise
    )


def _parse_otherwise(
    value: object,
    numeric_keys: frozenset[str],
    bool_keys: frozenset[str],
    sort_keys: frozenset[str],
    errors: list[str],
) -> DefensiveRule | None:
    """The defensive list, checked like the main one; None means cash."""
    if value is None:
        return None
    if not isinstance(value, dict):
        errors.append("market_filter 的 otherwise 必須是物件，要持有現金就省略")
        return None
    problems: list[str] = []
    for field in value:
        if field not in ("filters", "sort", "order", "top_n", "universe"):
            problems.append(f"不認得的欄位：{field}")
    rule = DefensiveRule(
        filters=_parse_filters(value.get("filters"), numeric_keys, bool_keys, problems),
        sort=_parse_sort(value.get("sort"), "sort" in value, sort_keys, problems),
        order=_parse_order(value.get("order"), problems),
        top_n=_parse_top(value.get("top_n"), problems),
        universe=_parse_universe(value.get("universe"), problems),
    )
    errors.extend(f"market_filter 的 otherwise：{problem}" for problem in problems)
    return rule


def _parse_range(
    value: object, name: str, limits: tuple[int, int], default: int, errors: list[str]
) -> int:
    """A plain integer inside ``limits`` (``default`` when left out)."""
    if value is None:
        return default
    low, high = limits
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        errors.append(f"market_filter 的 {name} 必須是 {low} 到 {high} 的整數")
        return default
    return value


def _parse_filters(
    value: object,
    numeric_keys: frozenset[str],
    bool_keys: frozenset[str],
    errors: list[str],
) -> tuple[SpecFilter, ...]:
    """Every condition, at most MAX_FILTERS of them, each with a distinct key."""
    if value is None:
        return ()
    if not isinstance(value, list):
        errors.append("filters 必須是清單")
        return ()
    if len(value) > MAX_FILTERS:
        errors.append(f"filters 最多 {MAX_FILTERS} 個")
    filters: list[SpecFilter] = []
    seen: set[str] = set()
    for index, item in enumerate(value, start=1):
        parsed = _parse_filter(item, index, numeric_keys, bool_keys, errors)
        if parsed is None:
            continue
        if parsed.key in seen:
            errors.append(f"篩選欄位重複：{parsed.key}")
            continue
        seen.add(parsed.key)
        filters.append(parsed)
    return tuple(filters)


def _parse_filter(
    item: object,
    index: int,
    numeric_keys: frozenset[str],
    bool_keys: frozenset[str],
    errors: list[str],
) -> SpecFilter | None:
    """One condition, dispatched on whether its key is numeric or boolean."""
    label = f"filters 第 {index} 項"
    if not isinstance(item, dict):
        errors.append(f"{label}必須是物件")
        return None
    key = item.get("key")
    if key is None:
        errors.append(f"{label}缺少 key")
        return None
    if not isinstance(key, str) or not key.strip():
        errors.append(f"{label}的 key 必須是文字")
        return None
    text = key.strip()
    if text in numeric_keys:
        return _parse_numeric_filter(text, item, errors)
    if text in bool_keys:
        return _parse_bool_filter(text, item, errors)
    errors.append(f"不認得的篩選欄位：{text}")
    return None


def _parse_numeric_filter(
    key: str, item: dict[object, object], errors: list[str]
) -> SpecFilter | None:
    """A numeric condition: at least one of min and max, both real finite numbers."""
    label = f"篩選欄位 {key}"
    for field in item:
        if field not in ("key", "min", "max"):
            errors.append(f"{label} 有不認得的欄位：{field}")
    if "equals" in item:
        errors.append(f"{label} 不支援 equals")
    has_min = "min" in item
    has_max = "max" in item
    low = _number(item.get("min"), f"{label} 的 min", errors) if has_min else None
    high = _number(item.get("max"), f"{label} 的 max", errors) if has_max else None
    if not has_min and not has_max:
        errors.append(f"{label} 需要 min 或 max")
        return None
    if has_min and has_max and low is not None and high is not None and low > high:
        errors.append(f"{label} 的 min 不可大於 max")
        return None
    return SpecFilter(key=key, min=low, max=high)


def _parse_bool_filter(
    key: str, item: dict[object, object], errors: list[str]
) -> SpecFilter | None:
    """A boolean condition: an exact true or false, no range."""
    label = f"篩選欄位 {key}"
    for field in item:
        if field not in ("key", "equals"):
            errors.append(f"{label} 有不認得的欄位：{field}")
    if "equals" not in item:
        errors.append(f"{label} 需要 equals")
        return None
    value = item["equals"]
    if not isinstance(value, bool):
        errors.append(f"{label} 的 equals 必須是布林值")
        return None
    return SpecFilter(key=key, equals=value)


def _number(value: object, label: str, errors: list[str]) -> float | None:
    """A real number: not a bool, not a string, not nan and not infinite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{label} 必須是數字")
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer too large for a float
        errors.append(f"{label} 必須是有限數字")
        return None
    if not math.isfinite(number):
        errors.append(f"{label} 必須是有限數字")
        return None
    return number
