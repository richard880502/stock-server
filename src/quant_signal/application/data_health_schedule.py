"""When is the data of one day or period due? (pure calendar rules for the health report)

A day is *expected* only when its calendar says so, and the data's due moment gives the
collectors time: ``due`` is the first instant at which absence counts as a miss. ``None``
means nothing is expected for that day.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from quant_signal.application.data_health_catalogue import Schedule
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.international_data import (
    fx_publication,
    is_us_session,
    night_publication,
    us_publication,
)
from quant_signal.quant.paper_calendar import is_trading_day, next_trading_day

MAX_SCAN_DAYS = 800
WEEKLY_READY = time(12, 0)


def tw_session(day: date, closed: frozenset[date]) -> bool:
    """A Taiwan trading day, unless the exchange was closed without notice (typhoon etc.)."""
    return is_trading_day(day) and day not in closed


def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, TAIPEI)


def daily_due(schedule: Schedule, day: date, closed: frozenset[date]) -> datetime | None:
    """Due moment of the daily data of ``day`` (timezone-aware), or None when nothing is
    expected."""
    kind = schedule.calendar
    if kind == "every_day":
        return _at(day, schedule.ready)
    if kind == "tw":
        if not tw_session(day, closed):
            return None
        due_day = day
        for _ in range(schedule.lag_sessions):
            due_day = next_trading_day(due_day)
        return _at(due_day, schedule.ready)
    if kind == "night":
        if not tw_session(day, closed) or schedule.series is None:
            return None
        return night_publication(day) + schedule.grace
    if kind == "us":
        if not is_us_session(day) or schedule.series is None:
            return None
        return us_publication(schedule.series)(day) + schedule.grace
    if kind == "fx":
        if not tw_session(day, closed):
            return None
        return fx_publication(day) + schedule.grace
    raise ValueError(f"not a daily schedule: {kind}")


def is_last_session_of_week(day: date, closed: frozenset[date]) -> bool:
    """The last Taiwan trading day of its ISO week (Friday, or Thursday before a holiday)."""
    if not tw_session(day, closed):
        return False
    week = day.isocalendar()[:2]
    cursor = day + timedelta(days=1)
    while cursor.isocalendar()[:2] == week:
        if tw_session(cursor, closed):
            return False
        cursor += timedelta(days=1)
    return True


def weekly_due(day: date, closed: frozenset[date]) -> datetime | None:
    """The weekly shareholding table of the week ending ``day`` is published over the
    weekend; absence counts from noon on the second day after the week's last session."""
    if not is_last_session_of_week(day, closed):
        return None
    return _at(day + timedelta(days=2), WEEKLY_READY)


def roll_to_session(day: date) -> date:
    """``day`` itself when it is a trading day, else the next one (statutory deadlines roll)."""
    return day if is_trading_day(day) else next_trading_day(day)


def monthly_due_date(label: str, deadline_day: int) -> date | None:
    """Deadline of the month ``YYYY-MM`` figures: ``deadline_day`` of the next month."""
    try:
        year, month = (int(part) for part in label.split("-"))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return roll_to_session(date(year, month, deadline_day))
    except ValueError:
        return None


# Statutory filing deadline per fiscal quarter: (month, day, years after the fiscal year).
_QUARTER_DEADLINES = {1: (5, 15, 0), 2: (8, 14, 0), 3: (11, 14, 0), 4: (3, 31, 1)}


def quarterly_due_date(label: str) -> date | None:
    """Deadline of the financial statements of ``YYYYQn`` (Q4 = the annual report)."""
    try:
        year_text, quarter_text = label.split("Q")
        month, day, extra = _QUARTER_DEADLINES[int(quarter_text)]
        return roll_to_session(date(int(year_text) + extra, month, day))
    except (ValueError, KeyError):
        return None


def period_due_date(schedule: Schedule, label: str) -> date | None:
    if schedule.calendar == "monthly" and schedule.deadline_day is not None:
        return monthly_due_date(label, schedule.deadline_day)
    if schedule.calendar == "quarterly":
        return quarterly_due_date(label)
    return None


def period_due(schedule: Schedule, label: str) -> datetime | None:
    """The end of the deadline day: absence counts as a miss from the next midnight."""
    due_day = period_due_date(schedule, label)
    return None if due_day is None else _at(due_day + timedelta(days=1), time(0, 0))


def sessions_after(calendar: str, latest: date, today: date) -> list[date]:
    """Days after ``latest`` up to ``today`` on which the dataset's calendar has a session."""
    out: list[date] = []
    cursor = latest + timedelta(days=1)
    for _ in range(MAX_SCAN_DAYS):
        if cursor > today:
            break
        if calendar == "every_day":
            out.append(cursor)
        elif calendar == "us":
            if is_us_session(cursor):
                out.append(cursor)
        elif is_trading_day(cursor):
            out.append(cursor)
        cursor += timedelta(days=1)
    return out
