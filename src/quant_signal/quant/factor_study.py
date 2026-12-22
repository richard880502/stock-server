"""Pure maths for the factor study: rank correlation, buckets and the summaries built on them.

No I/O, no database, no pydantic. The caller supplies the metric values and the forward returns
it already measured; this module only turns them into the numbers the report shows. Percentages
are in percent units (1.5 = 1.5%), shares are 0..1 fractions and forward returns are fractions
(0.05 = +5%).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

__all__ = [
    "BUCKETS",
    "COST_PCT",
    "EARLY_SHARE",
    "HORIZONS",
    "LAG",
    "MIN_DATES",
    "MIN_HISTORY",
    "MIN_NAMES",
    "MIN_PICKS",
    "MIN_TURNOVER",
    "STEP",
    "MetricDay",
    "MetricSummary",
    "PickDay",
    "SelectionSummary",
    "forward_return",
    "median_by_date",
    "metric_day",
    "pick_day",
    "sample_indexes",
    "spearman",
    "split_index",
    "summarize_metric",
    "summarize_selection",
]

STEP = 5
LAG = 1
HORIZONS = (5, 20, 60)
BUCKETS = 5
MIN_HISTORY = 40
MIN_NAMES = 50
MIN_DATES = 6
MIN_PICKS = 5
EARLY_SHARE = 0.6
COST_PCT = 0.585
MIN_TURNOVER = 20_000_000.0


@dataclass(frozen=True)
class MetricDay:
    """One sample date of one metric: how well its value ranked the forward returns."""

    day: date
    names: int
    ic: float
    bucket_excess: tuple[float, ...]


@dataclass(frozen=True)
class MetricSummary:
    """A metric measured over every sample date, split into the early and the late part."""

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
    bucket_excess_pct: tuple[float, ...]
    spread_pct: float
    top_excess_early_pct: float | None
    top_excess_late_pct: float | None


@dataclass(frozen=True)
class PickDay:
    """One sample date of one preset list: what the list did against the universe."""

    day: date
    count: int
    mean_return: float
    universe_mean: float
    beat_median_share: float


@dataclass(frozen=True)
class SelectionSummary:
    """A preset list measured over every sample date it has a result for."""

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
    up_market_dates: int = 0  # sample dates where the universe mean return was > 0
    excess_up_market_pct: float | None = None  # mean excess on those dates, percent
    down_market_dates: int = 0  # dates where the universe mean return was <= 0
    excess_down_market_pct: float | None = None
    raw_down_market_pct: float | None = None  # the list's own mean return there, percent


def forward_return(returns: np.ndarray, entry: int, horizon: int) -> float | None:
    """The forward return over ``horizon`` sessions starting after the ``entry`` session.

    ``returns[i]`` is that session's daily return and is nan when the stock has no row that day,
    which contributes 0: a stock that stops trading during the window (suspended, delisted)
    keeps its last price instead of dropping out, since dropping it would leave only the
    survivors. None when the stock has no row on the entry session (it could not be bought),
    or when the exit session is past the end of the array.
    """
    if horizon <= 0:
        return None
    if entry < 0 or entry + horizon >= len(returns):
        return None
    if not _is_finite(returns[entry]):
        return None
    window = np.nan_to_num(np.asarray(returns[entry + 1 : entry + horizon + 1], dtype=float))
    return float(np.prod(1.0 + window) - 1.0)


def sample_indexes(sessions: Sequence[date], *, min_history: int = MIN_HISTORY) -> list[int]:
    """Indexes of the sample dates in ``sessions`` (ascending): the last session of every
    calendar week that has at least ``min_history`` sessions before it.

    Tied to the calendar, not counted from either end, so a date stays a sample date when
    sessions are added before or after it: only the running week's date moves.
    """
    weeks = [day.isocalendar()[:2] for day in sessions]
    return [
        index
        for index in range(min_history, len(sessions))
        if index + 1 == len(sessions) or weeks[index + 1] != weeks[index]
    ]


def split_index(count: int, early_share: float = EARLY_SHARE) -> int:
    """The index the early part ends at: everything before it is early, it and after is late."""
    return int(count * early_share)


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Rank correlation with average ranks for ties; None when it cannot be measured."""
    if len(x) != len(y) or len(x) < 3:
        return None
    left = np.asarray([float(value) for value in x], dtype=float)
    right = np.asarray([float(value) for value in y], dtype=float)
    if not np.all(np.isfinite(left)) or not np.all(np.isfinite(right)):
        return None
    left_ranks = _average_ranks(left)
    right_ranks = _average_ranks(right)
    if left_ranks.std() == 0 or right_ranks.std() == 0:
        return None
    return float(np.corrcoef(left_ranks, right_ranks)[0, 1])


def metric_day(
    day: date,
    values: Sequence[float | None],
    forwards: Sequence[float | None],
    *,
    buckets: int = BUCKETS,
    min_names: int = MIN_NAMES,
) -> MetricDay | None:
    """Measure one metric on one sample date, or None when there is too little to measure."""
    pairs = [
        (float(value), float(forward))
        for value, forward in zip(values, forwards, strict=True)
        if _is_finite(value) and _is_finite(forward)
    ]
    if len(pairs) < min_names:
        return None
    if len({value for value, _ in pairs}) < buckets:
        return None
    ic = spearman([value for value, _ in pairs], [forward for _, forward in pairs])
    if ic is None:
        return None

    mean_forward = float(np.mean([forward for _, forward in pairs]))
    excess = np.asarray([forward - mean_forward for _, forward in pairs], dtype=float)
    # Stable sort on the value, so tied values keep the order they came in.
    order = sorted(range(len(pairs)), key=lambda index: pairs[index][0])
    bucket_excess = tuple(
        float(np.mean(excess[group])) if len(group) else math.nan
        for group in np.array_split(order, buckets)
    )
    return MetricDay(day=day, names=len(pairs), ic=ic, bucket_excess=bucket_excess)


def summarize_metric(
    key: str,
    horizon: int,
    days: Sequence[MetricDay],
    *,
    split_day: date,
    step: int = STEP,
    positions: Mapping[date, int] | None = None,
    min_dates: int = MIN_DATES,
) -> MetricSummary | None:
    """Summarize one metric over every sample date, or None when there are too few of them."""
    ordered = sorted(days, key=lambda day: day.day)
    if len(ordered) < min_dates:
        return None

    ics = [day.ic for day in ordered]
    ic_mean = float(np.mean(ics))
    std = float(np.std(ics, ddof=1)) if len(ics) > 1 else 0.0
    ic_ir = ic_mean / std if std else None
    spacing = step
    if positions is not None and len(ordered) > 1:
        spacing = (positions[ordered[-1].day] - positions[ordered[0].day]) / (len(ordered) - 1)
    ic_t = None if ic_ir is None else ic_ir * math.sqrt(len(ics) * min(1.0, spacing / horizon))
    early = [day for day in ordered if day.day < split_day]
    late = [day for day in ordered if day.day >= split_day]

    width = max(len(day.bucket_excess) for day in ordered)
    columns = [
        [day.bucket_excess[index] for day in ordered if index < len(day.bucket_excess)]
        for index in range(width)
    ]
    bucket_pct = tuple(round(float(np.mean(column)) * 100, 4) for column in columns if column)
    spread_pct = round(bucket_pct[-1] - bucket_pct[0], 4) if bucket_pct else 0.0

    return MetricSummary(
        key=key,
        horizon=horizon,
        dates=len(ordered),
        names=int(float(np.median([day.names for day in ordered]))),
        first_day=ordered[0].day,
        last_day=ordered[-1].day,
        ic_mean=round(ic_mean, 4),
        ic_ir=None if ic_ir is None else round(ic_ir, 4),
        ic_t=None if ic_t is None else round(ic_t, 4),
        ic_positive_share=round(float(np.mean([1.0 if ic > 0 else 0.0 for ic in ics])), 4),
        ic_early=None if not early else round(float(np.mean([day.ic for day in early])), 4),
        ic_late=None if not late else round(float(np.mean([day.ic for day in late])), 4),
        bucket_excess_pct=bucket_pct,
        spread_pct=spread_pct,
        top_excess_early_pct=_top_excess_pct(early),
        top_excess_late_pct=_top_excess_pct(late),
    )


def pick_day(
    day: date,
    picks: Sequence[float | None],
    universe: Sequence[float | None],
    *,
    min_picks: int = MIN_PICKS,
) -> PickDay | None:
    """Measure one preset list on one sample date, or None when there is too little to measure."""
    pick_values = [float(value) for value in picks if _is_finite(value)]
    universe_values = [float(value) for value in universe if _is_finite(value)]
    if len(pick_values) < min_picks or not universe_values:
        return None

    median = float(np.median(universe_values))
    return PickDay(
        day=day,
        count=len(pick_values),
        mean_return=float(np.mean(pick_values)),
        universe_mean=float(np.mean(universe_values)),
        beat_median_share=float(np.mean([1.0 if value > median else 0.0 for value in pick_values])),
    )


def _independent(
    ordered: list[PickDay], horizon: int, step: int, positions: Mapping[date, int] | None
) -> list[PickDay]:
    """The dates whose forward windows do not overlap: at least ``horizon`` sessions apart by
    ``positions`` (each date's index in the session calendar), or, without it, every
    ceil(horizon / step)-th date."""
    if positions is None:
        return ordered[:: max(1, math.ceil(horizon / step))]
    kept: list[PickDay] = []
    for item in ordered:
        if not kept or positions[item.day] - positions[kept[-1].day] >= horizon:
            kept.append(item)
    return kept


def median_by_date(
    lists: Sequence[Sequence[object]], *, min_values: int = MIN_PICKS
) -> float | None:
    """Mean over the sample dates of each date's median figure, or None when no date counts.

    A date is skipped when fewer than ``min_values`` of its values are usable.
    """
    medians: list[float] = []
    for values in lists:
        usable = [float(value) for value in values if _is_finite(value)]
        if len(usable) >= min_values:
            medians.append(float(np.median(usable)))
    return float(np.mean(medians)) if medians else None


def summarize_selection(
    key: str,
    horizon: int,
    days: Sequence[PickDay],
    *,
    split_day: date,
    step: int = STEP,
    positions: Mapping[date, int] | None = None,
    cost_pct: float = COST_PCT,
    min_dates: int = MIN_DATES,
) -> SelectionSummary | None:
    """Summarize one preset list over every sample date, or None when there are too few."""
    ordered = sorted(days, key=lambda day: day.day)
    if len(ordered) < min_dates:
        return None

    excess = [(day.mean_return - day.universe_mean) * 100 for day in ordered]
    early = [value for value, day in zip(excess, ordered, strict=True) if day.day < split_day]
    late = [value for value, day in zip(excess, ordered, strict=True) if day.day >= split_day]

    # A flat universe counts as a down market, so the two groups cover every date.
    up_days = [day for day in ordered if day.universe_mean > 0]
    down_days = [day for day in ordered if day.universe_mean <= 0]
    up_excess = [(day.mean_return - day.universe_mean) * 100 for day in up_days]
    down_excess = [(day.mean_return - day.universe_mean) * 100 for day in down_days]

    independent = _independent(ordered, horizon, step, positions)
    independent_excess = [
        (day.mean_return - day.universe_mean) * 100 - cost_pct for day in independent
    ]
    enough = len(independent) >= 3

    return SelectionSummary(
        key=key,
        horizon=horizon,
        dates=len(ordered),
        avg_count=round(float(np.mean([day.count for day in ordered])), 4),
        first_day=ordered[0].day,
        last_day=ordered[-1].day,
        excess_pct=round(float(np.mean(excess)), 4),
        median_excess_pct=round(float(np.median(excess)), 4),
        win_share=round(float(np.mean([1.0 if value > 0 else 0.0 for value in excess])), 4),
        hit_share=round(float(np.mean([day.beat_median_share for day in ordered])), 4),
        excess_early_pct=None if not early else round(float(np.mean(early)), 4),
        excess_late_pct=None if not late else round(float(np.mean(late)), 4),
        worst_excess_pct=round(min(excess), 4),
        raw_return_pct=round(float(np.mean([day.mean_return for day in ordered])) * 100, 4),
        independent_dates=len(independent),
        independent_net_excess_pct=(
            None if not enough else round(float(np.mean(independent_excess)), 4)
        ),
        independent_win_share=(
            None
            if not enough
            else round(
                float(np.mean([1.0 if value > 0 else 0.0 for value in independent_excess])), 4
            )
        ),
        up_market_dates=len(up_days),
        excess_up_market_pct=None if not up_excess else round(float(np.mean(up_excess)), 4),
        down_market_dates=len(down_days),
        excess_down_market_pct=None if not down_excess else round(float(np.mean(down_excess)), 4),
        raw_down_market_pct=(
            None
            if not down_days
            else round(float(np.mean([day.mean_return for day in down_days])) * 100, 4)
        ),
    )


def _is_finite(value: object) -> bool:
    """Whether a value can be used: not None, not a bool, not nan and not infinite."""
    if value is None or isinstance(value, bool):
        return False
    if not isinstance(value, (int, float, np.integer, np.floating)):
        return False
    return math.isfinite(float(value))


def _average_ranks(values: np.ndarray) -> np.ndarray:
    """Ranks 1..n with tied values sharing the average of the ranks they span."""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    # np.unique returns the values sorted, so the first rank of a group is where it starts.
    first = np.cumsum(counts) - counts + 1
    average = first + (counts - 1) / 2.0
    return average[inverse].astype(float)


def _top_excess_pct(days: Sequence[MetricDay]) -> float | None:
    """Mean of the highest-value bucket over ``days``, in percent."""
    values = [day.bucket_excess[-1] for day in days if day.bucket_excess]
    return round(float(np.mean(values)) * 100, 4) if values else None
