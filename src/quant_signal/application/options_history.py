"""Older TXO institutional option history, and recent days the official feed missed.

Runs in the sync worker after the TAIFEX refresh, outside the trading window only:

- *Recent days*: a session among the last ``RECENT_SESSIONS`` that still has no rows
  ``GRACE`` after its publication time is fetched from FinMind, together with everything
  after it; retried at most every ``RETRY_AFTER`` while still missing.
- *History*: each calendar year from ``history_start`` to last year, newest first, once
  (``fetch_coverage``). The part of the current year older than the recent sessions is
  fetched once the same way when it has holes.

Only complete days (call and put of all three investor classes) are written, with
insert-or-ignore, so stored official rows are never replaced. Failures are logged and never
raise into the price sync.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.derivatives_data import SESSION_START, is_session, recent_sessions
from quant_signal.domain.derivatives import OptionsInstitutionalDay
from quant_signal.domain.models import FetchCoverage
from quant_signal.infrastructure.providers import finmind as src
from quant_signal.infrastructure.providers.taifex import available_at

logger = logging.getLogger(__name__)

SOURCE = "finmind_options"
DATASET = "options_institutional"
RECENT_SESSIONS = 30
GRACE = timedelta(hours=3)  # how long after publication the official feed may still be late
RETRY_AFTER = timedelta(hours=2)
# A history period is only recorded as done when at least this share of its sessions came
# back complete; a short or empty answer is asked for again after the retry delay.
MIN_HISTORY_SHARE = 0.9
BLOCKED = "finmind:blocked"  # keys of the retry-after map
RECENT = "finmind:recent"


class OptionsFetcher(Protocol):
    async def fetch_options_institutional(self, start: date, end: date) -> str: ...


def complete_days(rows: list[OptionsInstitutionalDay]) -> list[OptionsInstitutionalDay]:
    """The rows of the days that have all six call/put x investor combinations."""
    by_day: dict[date, list[OptionsInstitutionalDay]] = defaultdict(list)
    for row in rows:
        by_day[row.trading_date].append(row)
    return [
        row
        for day in sorted(by_day)
        if len({(r.call_put, r.investor) for r in by_day[day]}) == 6
        for row in by_day[day]
    ]


async def _fetch_and_store(
    repository: Any, finmind: OptionsFetcher, start: date, end: date
) -> tuple[int, int]:
    """Returns (rows kept, rows new)."""
    text = await finmind.fetch_options_institutional(start, end)
    rows = complete_days(
        [r for r in src.parse_options_institutional(text) if start <= r.trading_date <= end]
    )
    written = await repository.upsert_options_institutional(rows) if rows else 0
    logger.info("options history %s..%s: %s rows, %s new", start, end, len(rows), written)
    return len(rows), written


async def _missing(repository: Any, sessions: list[date]) -> list[date]:
    if not sessions:
        return []
    stored = await repository.options_institutional_dates(sessions[0], sessions[-1])
    return [day for day in sessions if day not in stored]


def _sessions_between(start: date, end: date) -> list[date]:
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [day for day in days if is_session(day)]


async def _pending_history(
    repository: Any, history_start: date, today: date, recent_start: date
) -> list[tuple[str, date, date]]:
    """``(coverage period, start, end)`` still to fetch, newest first."""
    jobs: list[tuple[str, date, date]] = []
    january = max(date(today.year, 1, 1), history_start)
    older_this_year = _sessions_between(january, recent_start - timedelta(days=1))
    if await _missing(repository, older_this_year):
        jobs.append((f"{today.year}-ytd", january, older_this_year[-1]))
    for year in range(today.year - 1, history_start.year - 1, -1):
        jobs.append((str(year), max(date(year, 1, 1), history_start), date(year, 12, 31)))
    done = await repository.list_fetch_coverage(SOURCE, DATASET, "*", [job[0] for job in jobs])
    return [job for job in jobs if job[0] not in done]


async def refresh_options_history(
    repository: Any,
    finmind: OptionsFetcher,
    *,
    now: datetime | None = None,
    attempts: dict[str, datetime] | None = None,
    history_start: date = date(2019, 1, 2),
    request_budget: int = 1,
    after_close: str = "15:30",
    retry_after: timedelta = RETRY_AFTER,
) -> int:
    """Run what is due within ``request_budget`` requests; returns the rows newly written."""
    moment = now or datetime.now(UTC)
    local = moment.astimezone(TAIPEI)
    today = local.date()
    tried = attempts if attempts is not None else {}
    hour, minute = (int(part) for part in after_close.split(":"))
    if is_session(today) and SESSION_START <= local.time() < time(hour, minute):
        return 0

    def throttled(key: str) -> bool:
        last = tried.get(key)
        return last is not None and moment - last < retry_after

    if throttled(BLOCKED):
        return 0

    async def run(key: str, start: date, end: date) -> tuple[int, int] | None:
        """None when it failed (logged; remembered under ``key``)."""
        try:
            return await _fetch_and_store(repository, finmind, start, end)
        except Exception as exc:
            tried[key] = moment
            if isinstance(exc, src.FinMindUnavailable):
                tried[BLOCKED] = moment
                logger.warning("options history: %s", exc)
            else:
                logger.exception("options history %s..%s failed", start, end)
            rollback = getattr(getattr(repository, "session", None), "rollback", None)
            if rollback is not None:  # a failed statement poisons the shared session
                await rollback()
            return None

    written, budget = 0, request_budget
    recent = [day for day in recent_sessions(today, RECENT_SESSIONS) if day >= history_start]
    if not recent:
        return 0
    overdue = await _missing(
        repository, [day for day in recent if available_at(day) + GRACE < moment]
    )
    if overdue and budget > 0 and not throttled(RECENT):
        budget -= 1
        tried[RECENT] = moment
        result = await run(RECENT, overdue[0], today)
        if result is not None:
            written += result[1]
        elif throttled(BLOCKED):
            return written

    for period, start, end in await _pending_history(repository, history_start, today, recent[0]):
        if budget <= 0:
            break
        if throttled(period):
            continue
        budget -= 1
        # Remembered before the request: a cancelled tick or a failed coverage write must
        # not make the next tick download the same period again.
        tried[period] = moment
        result = await run(period, start, end)
        if result is None:
            if throttled(BLOCKED):
                break
            continue
        kept, new = result
        written += new
        expected = len(_sessions_between(start, end)) * 6
        if kept < expected * MIN_HISTORY_SHARE:
            logger.warning(
                "options history %s: %s of about %s rows; asking again later",
                period,
                kept,
                expected,
            )
            continue
        await repository.record_fetch_coverage(
            [
                FetchCoverage(
                    source=SOURCE,
                    dataset=DATASET,
                    symbol="*",
                    period=period,
                    status="ok",
                    row_count=kept,
                    fetched_at=moment,
                )
            ]
        )
        tried.pop(period, None)
    return written
