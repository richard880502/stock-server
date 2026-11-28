"""The current window and the attention baseline shared by the media and crowd layers.

Current window ("today" in the API, kept for compatibility): when ``as_of`` is the current
Taipei day it is the trailing 24 hours ending now, so at 01:00 or on a Sunday it still holds a
day's worth of news and posts; for a past ``as_of`` it is that calendar day, 00:00-24:00
Taipei. Either way it is 24 hours long.

Baseline: full calendar days this layer was really collecting (on or after the first full day
after its first successful poll/run; the partial first day never counts), before ``as_of``, of
the same kind as the current window - trading days or non-trading days, since weekend volume is
structurally lower - or every covered day when fewer than 5 of that kind exist yet. Fewer than
5 baseline days in all: no level and no z.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from quant_signal.application.derivatives_data import is_session

TAIPEI = ZoneInfo("Asia/Taipei")
WINDOW_HOURS = 24
BASELINE_DAYS = 20
BASELINE_LOOKBACK_DAYS = 42
MIN_SAME_KIND = 5


@lru_cache(maxsize=4096)
def trading_day(day: date) -> bool:
    return is_session(day)


@dataclass(frozen=True)
class CurrentWindow:
    as_of: date
    start: datetime
    end: datetime  # exclusive; also the as-of cutoff of every read
    rolling: bool  # trailing 24 hours (as_of is today) rather than the calendar day
    kind_day: date  # the day whose kind (trading or not) the window is compared with

    @property
    def hours(self) -> int:
        return WINDOW_HOURS


def current_window(as_of: date, now: datetime) -> CurrentWindow:
    today = now.astimezone(TAIPEI).date()
    if as_of == today:
        end = now
        # the kind of the day holding most of the window (01:00 Sunday -> Saturday's kind)
        kind_day = (end - timedelta(hours=WINDOW_HOURS / 2)).astimezone(TAIPEI).date()
        return CurrentWindow(as_of, end - timedelta(hours=WINDOW_HOURS), end, True, kind_day)
    start = datetime.combine(as_of, time.min, TAIPEI)
    return CurrentWindow(as_of, start, start + timedelta(days=1), False, as_of)


def first_full_day(moment: datetime | None) -> date | None:
    """The first Taipei calendar day entirely after ``moment`` (that day itself when
    ``moment`` is exactly midnight)."""
    if moment is None:
        return None
    local = moment.astimezone(TAIPEI)
    return local.date() if local.time() == time.min else local.date() + timedelta(days=1)


def baseline_days(
    as_of: date,
    covered_from: date | None,
    kind_day: date,
    *,
    covered: Iterable[date] | None = None,
) -> tuple[list[date], str | None]:
    """``(days, kind)``: the baseline days before ``as_of`` (oldest first) and which kind
    was used (``trading`` / ``non_trading`` / ``all``; ``None`` when nothing is covered).

    ``covered`` optionally narrows the days further (the crowd layer only counts a day whose
    board was read in the evening)."""
    if covered_from is None:
        return [], None
    allowed = set(covered) if covered is not None else None
    candidates = [
        day
        for day in (as_of - timedelta(days=back) for back in range(BASELINE_LOOKBACK_DAYS, 0, -1))
        if day >= covered_from and (allowed is None or day in allowed)
    ]
    if not candidates:
        return [], None
    trading = trading_day(kind_day)
    same = [day for day in candidates if trading_day(day) == trading]
    if len(same) >= MIN_SAME_KIND:
        return same[-BASELINE_DAYS:], "trading" if trading else "non_trading"
    return candidates[-BASELINE_DAYS:], "all"
