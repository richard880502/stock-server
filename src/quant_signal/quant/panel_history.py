"""How far back each screener metric goes in the stored history (the "panel").

Pure helpers, standard library only. Most metrics exist on every sample date; some only from
the day their source began to be collected (market value, valuation, securities lending) or
from the day enough price history had built up (120-day returns). A strategy can only be
tested from the first sample date all of its metrics exist on.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date

__all__ = ["MIN_VALUES", "count_values", "history_start", "min_history_dates", "window_start"]

MIN_VALUES = 5
"""Stocks that must have a value on a date for the metric to count as present that day
(the same number of picks a list needs to be measured)."""


def count_values(
    rows: Iterable[object], keys: Sequence[str], value_of: Callable[[object, str], object]
) -> dict[str, int]:
    """Per key, how many rows have a usable value: a boolean or a finite number."""
    counts = dict.fromkeys(keys, 0)
    for row in rows:
        for key in keys:
            value = value_of(row, key)
            unwrap = getattr(value, "item", None)  # a numpy scalar
            if callable(unwrap):
                value = unwrap()
            if isinstance(value, bool) or (
                isinstance(value, (int, float)) and math.isfinite(value)
            ):
                counts[key] += 1
    return counts


def history_start(
    days: Sequence[date], counts: Sequence[int], *, minimum: int = MIN_VALUES
) -> date | None:
    """The first date on which at least ``minimum`` stocks have a value, or None when no date
    has (the metric cannot be used at all).

    ``days`` ascend and ``counts`` align with them. Before this date no rule that reads the
    metric can list ``minimum`` stocks, so leaving those dates out of a test changes nothing
    it measures. A later date with too few values (a week the source was missing) stays inside
    the test: the rules simply list nothing that day, exactly as when every date is measured.
    """
    if len(days) != len(counts):
        raise ValueError("days and counts must have the same length")
    for day, count in zip(days, counts, strict=True):
        if count >= minimum:
            return day
    return None


def window_start(keys: Iterable[str], history: Mapping[str, date]) -> tuple[date | None, list[str]]:
    """The first date every key has data on, and the keys that have no history at all.

    The date is None when ``keys`` is empty or any key is missing from ``history``.
    """
    wanted = sorted(set(keys))
    missing = [key for key in wanted if key not in history]
    if missing or not wanted:
        return None, missing
    return max(history[key] for key in wanted), []


def min_history_dates(hold_sessions: int, *, step: int, min_periods: int) -> int:
    """The fewest sample dates on which a list held for ``hold_sessions`` can complete
    ``min_periods`` holding periods: a new list every ``hold_sessions // step`` dates, and the
    newest date opens no period because nothing follows it."""
    every = max(hold_sessions // step, 1)
    return (min_periods - 1) * every + 2
