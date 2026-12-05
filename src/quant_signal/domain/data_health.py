"""Data health (資料健康狀態): what arrived for each dataset on each day, and what is overdue.

Pure rules and the read models of the report; the catalogue of datasets lives in
``application/data_health_catalogue.py``, the queries in
``infrastructure/db/health_repository.py``.

One cell is one (dataset, day). Its status follows from three facts only: how many rows
arrived for that day, when the day's data was *due* (``None`` = nothing is expected: weekend,
holiday, an unscheduled closure, a day before collection began), and what the dataset's recent
normal looks like. A day is never ``missing`` before it is due.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from statistics import median
from typing import Literal

from pydantic import BaseModel

CellStatus = Literal["complete", "partial", "missing", "not_expected", "pending"]
Level = Literal["ok", "watch", "alert"]

# A day with fewer rows than this share of the recent normal is "partial".
PARTIAL_RATIO = 0.6
# How many earlier days make up the "recent normal", and how many are needed to judge at all.
NORMAL_WINDOW = 20
NORMAL_MIN_DAYS = 5
# Consecutive missing expected days at which a daily dataset turns from 留意 to 異常.
ALERT_RUN = 2

LEVEL_LABELS: dict[str, str] = {"ok": "正常", "watch": "留意", "alert": "異常"}


def recent_normal(history: Sequence[int]) -> float | None:
    """Median of the last ``NORMAL_WINDOW`` positive counts, or None with too little history."""
    usable = [count for count in history if count > 0][-NORMAL_WINDOW:]
    if len(usable) < NORMAL_MIN_DAYS:
        return None
    return float(median(usable))


def classify_cell(
    *,
    count: int,
    due: datetime | None,
    now: datetime,
    today: date,
    normal: float | None,
    due_day: date | None = None,
    check_partial: bool = True,
) -> CellStatus:
    """Status of one (dataset, day) cell.

    ``due``: the moment the day's data should be stored (None: nothing expected).
    ``due_day``: the Taipei calendar day ``due`` falls on (pending only when it is today).
    Rows that arrived before the due moment count as complete only when they already reach the
    normal size (a half-loaded day is still arriving, so it is ``pending``, not ``partial``).
    """
    if due is None:
        return "not_expected"
    is_due = now >= due
    low = (
        check_partial
        and normal is not None
        and normal > 0
        and count < PARTIAL_RATIO * normal
    )
    if count > 0:
        if not is_due:
            return "pending" if low else "complete"
        return "partial" if low else "complete"
    if is_due:
        return "missing"
    return "pending" if due_day == today else "not_expected"


def missing_run(statuses: Sequence[CellStatus]) -> int:
    """Consecutive ``missing`` cells at the newest end, oldest first in ``statuses``.

    ``not_expected`` and ``pending`` cells neither add to the run nor end it (a weekend inside
    a gap does not heal it; a day that is still arriving is not yet a miss); a ``complete`` or
    ``partial`` cell ends it.
    """
    run = 0
    for status in reversed(statuses):
        if status == "missing":
            run += 1
        elif status in ("complete", "partial"):
            break
    return run


def run_start(days: Sequence[date], statuses: Sequence[CellStatus], run: int) -> date | None:
    """The date of the oldest cell of the current missing run (None when there is none)."""
    if run <= 0:
        return None
    seen = 0
    for day, status in zip(reversed(days), reversed(statuses), strict=True):
        if status == "missing":
            seen += 1
            if seen == run:
                return day
        elif status in ("complete", "partial"):
            break
    return None


def dataset_level(
    *, run: int, latest_status: CellStatus | None, has_data: bool, periodic: bool
) -> Level:
    """留意 / 異常 for one dataset.

    A periodic dataset (weekly, monthly, quarterly) is expected once per period, so one missed
    period is already 異常. A daily dataset is 留意 after one missed day and 異常 from
    ``ALERT_RUN``. A dataset that never stored anything, or whose newest expected day is
    partial, is 留意.
    """
    if run >= (1 if periodic else ALERT_RUN):
        return "alert"
    if run >= 1 or not has_data or latest_status == "partial":
        return "watch"
    return "ok"


def worst(levels: Sequence[Level]) -> Level:
    if "alert" in levels:
        return "alert"
    if "watch" in levels:
        return "watch"
    return "ok"


# --- read models ----------------------------------------------------------------------------


class DayCell(BaseModel):
    day: date
    status: CellStatus
    count: int


class DatasetHealth(BaseModel):
    key: str
    name: str
    group: str
    origin: str
    cadence: str
    cadence_note: str
    level: Level
    latest_date: date | None
    # Expected days after the latest stored date, up to today (0 = up to date).
    age_sessions: int | None
    missing_run: int
    missing_since: date | None
    # Rows on the newest day that has data, and the recent normal it is compared with.
    latest_count: int | None
    normal_count: int | None
    note: str | None = None
    days: list[DayCell]


class Problem(BaseModel):
    key: str
    name: str
    level: Level
    since: date | None
    missed: int
    message: str


class SourceDay(BaseModel):
    day: date
    # None: this day's figure is not recorded anywhere.
    requests: int | None = None
    blocked: int | None = None
    errors: int | None = None
    records: int | None = None


class SourceHealth(BaseModel):
    key: str
    name: str
    # "requests": real request counts; "records": only the outcomes the collectors store.
    mode: Literal["requests", "records"]
    cap: int | None = None
    cap_note: str | None = None
    blocked_now: bool = False
    blocked_until: datetime | None = None
    note: str | None = None
    days: list[SourceDay]


class HealthReport(BaseModel):
    as_of: datetime
    days: list[date]
    overall: Level
    overall_label: str
    summary: str
    problems: list[Problem]
    datasets: list[DatasetHealth]
    sources: list[SourceHealth]


class HealthStatus(BaseModel):
    """The few fields the app header needs."""

    as_of: datetime
    overall: Level
    overall_label: str
    summary: str
    problem_count: int
    problems: list[Problem]
