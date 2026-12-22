"""Fills the daily index closes back to ``index_history_start`` and keeps them current.

One request is one calendar month of one exchange. A side feed: outside the trading session
only, a few months per tick, newest first. A finished month is recorded in ``fetch_coverage``
once it was stored, so the fill resumes by itself; the running month is asked again until it
holds the newest published session. An answer that is not the month's report (refused, or a
finished month without rows) is never recorded.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.fundamentals_data import trading_session_open
from quant_signal.application.index_ports import (
    IndexCloseProvider,
    IndexCloseRepository,
)
from quant_signal.application.publication_time import stamp_available_at
from quant_signal.application.sync_jobs import MARKET_SOURCES
from quant_signal.domain.market_position import IndexClose, IndexReportRefused
from quant_signal.domain.models import FetchCoverage
from quant_signal.quant.paper_calendar import is_trading_day

logger = logging.getLogger(__name__)

INDEX_DATASET = "index_daily"
# From this Taipei hour a session's close is expected to be in the monthly report.
PUBLISHED_HOUR = 15
# The close counts as known from 18:00 Taipei of its day, like the other end-of-day reports.
AVAILABLE_HOUR = 18
# The running month is asked at most this often while the newest session is not in it yet
# (a late report, or an unscheduled closure the calendar does not know).
OPEN_MONTH_RECHECK = timedelta(hours=1)
MAX_MONTH_FAILURES = 3
# A month that failed that often is left alone this long, so it does not block older ones.
SKIP_FOR = timedelta(hours=24)

# Per (market, first day of month): failed tries, and until when the month is skipped.
_failures: dict[tuple[str, date], int] = {}
_skip_until: dict[tuple[str, date], datetime] = {}
# When the running month of a market was last asked.
_open_asked: dict[str, datetime] = {}


def reset_index_history_state() -> None:
    """Forget the in-memory failures and checks (tests)."""
    _failures.clear()
    _skip_until.clear()
    _open_asked.clear()


def expected_session(now: datetime) -> date:
    """The newest session whose close should be published by now."""
    local = now.astimezone(TAIPEI)
    day = local.date() if local.hour >= PUBLISHED_HOUR else local.date() - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def _months(start: date, end: date) -> list[date]:
    """First days of the months from ``end`` back to ``start``, newest first."""
    month, first = end.replace(day=1), start.replace(day=1)
    months: list[date] = []
    while month >= first:
        months.append(month)
        month = (month - timedelta(days=1)).replace(day=1)
    return months


async def _pending(
    repository: IndexCloseRepository, market: str, *, start: date, now: datetime
) -> list[date]:
    """Months of one market still to ask for, newest first."""
    expected = expected_session(now)
    this_month = now.astimezone(TAIPEI).date().replace(day=1)
    months = _months(start, expected)
    covered = await repository.list_fetch_coverage(
        MARKET_SOURCES[market], INDEX_DATASET, market, [f"{month:%Y-%m}" for month in months]
    )
    pending = [m for m in months if m < this_month and f"{m:%Y-%m}" not in covered]
    if expected >= this_month:
        latest = await repository.latest_index_close_date(market)
        asked = _open_asked.get(market)
        if (latest is None or latest < expected) and (
            asked is None or now - asked >= OPEN_MONTH_RECHECK
        ):
            pending.insert(0, this_month)
    return pending


async def _fetch_month(
    repository: IndexCloseRepository,
    provider: IndexCloseProvider,
    market: str,
    month: date,
    *,
    start: date,
    now: datetime,
) -> int:
    source = MARKET_SOURCES[market]
    closed = month < now.astimezone(TAIPEI).date().replace(day=1)
    if not closed:
        _open_asked[market] = now
    closes = await provider.fetch_index_closes(month)
    if closed and not closes:
        raise IndexReportRefused(f"{market} {month:%Y-%m}: no rows for a finished month")
    rows = [
        IndexClose(
            market=market,
            trading_date=day,
            close=close,
            source=source,
            available_at=stamp_available_at(
                datetime(day.year, day.month, day.day, AVAILABLE_HOUR, tzinfo=TAIPEI), now
            ),
        )
        for day, close in closes
        if day >= start
    ]
    await repository.save_index_closes(rows)
    if closed:
        await repository.record_fetch_coverage(
            [
                FetchCoverage(
                    source=source,
                    dataset=INDEX_DATASET,
                    symbol=market,
                    period=f"{month:%Y-%m}",
                    status="ok",
                    row_count=len(rows),
                    fetched_at=now,
                )
            ]
        )
    return len(rows)


async def refresh_index_history(
    repository: IndexCloseRepository,
    providers: Mapping[str, IndexCloseProvider],
    *,
    now: datetime,
    attempts: dict[str, datetime],
    history_start: date,
    months_per_tick: int,
    retry_after: timedelta,
) -> int:
    """Fetch up to ``months_per_tick`` market-months, newest first; returns how many were done.

    A failure propagates (nothing is recorded for that month) and the next call waits
    ``retry_after``; so does a run cancelled at the feed's time budget.
    """
    if trading_session_open(now):
        return 0
    failed_at = attempts.get(INDEX_DATASET)
    if failed_at is not None and now - failed_at < retry_after:
        return 0
    queue: list[tuple[date, str]] = []
    for market in providers:
        queue.extend(
            (month, market)
            for month in await _pending(repository, market, start=history_start, now=now)
            if _skip_until.get((market, month), now) <= now
        )
    # Newest first across both markets, so the recent year is there after a few ticks.
    queue.sort(key=lambda item: item[0], reverse=True)
    done = 0
    for month, market in queue[:months_per_tick]:
        try:
            stored = await _fetch_month(
                repository, providers[market], market, month, start=history_start, now=now
            )
        except BaseException:
            attempts[INDEX_DATASET] = now
            # The running month is never set aside: it has its own slower recheck, and
            # skipping it for a day would delay the newest close.
            if month >= now.astimezone(TAIPEI).date().replace(day=1):
                raise
            key = (market, month)
            _failures[key] = _failures.get(key, 0) + 1
            if _failures[key] >= MAX_MONTH_FAILURES:
                del _failures[key]
                _skip_until[key] = now + SKIP_FOR
            raise
        _failures.pop((market, month), None)
        done += 1
        logger.info(
            "index history: %s %s stored %s closes, %s month(s) remaining",
            market,
            f"{month:%Y-%m}",
            stored,
            len(queue) - done,
        )
    attempts.pop(INDEX_DATASET, None)
    return done
