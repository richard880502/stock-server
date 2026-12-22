"""Fills whole-market history older than the daily refresh's window, a few days per tick.

``MARKET`` sync jobs own the last ``sync_market_lookback_days``; this side feed owns
``history_start`` up to the day before that window. It runs only outside the trading
session, takes the newest missing weekdays first and stores each one through
``MarketSnapshotSyncService``, so rows and ``fetch_coverage`` look exactly like the
regular job's and the fill resumes by itself after a restart.

An old day recorded ``empty`` or without its reports is practically never asked again, so
this feed is stricter than the regular job: a day is a holiday only when both exchanges
answer empty, and rows without any flows or credit balances are not stored. A day that
keeps failing is left alone for ``SKIP_FOR`` and then tried again.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.fundamentals_data import trading_session_open
from quant_signal.application.market_sync import (
    MARKET_STOCK_DATASET,
    IncompleteMarketDay,
    MarketSnapshotProvider,
    MarketSnapshotRepository,
    MarketSnapshotSyncService,
    pending_snapshot_days,
)
from quant_signal.application.sync_jobs import MARKET_CODES, MARKET_SOURCES, market_sibling
from quant_signal.quant.paper_calendar import is_trading_day

logger = logging.getLogger(__name__)

MARKET_HISTORY = "market_history"
# Finding the missing days reads the coverage of the whole range (~1,500 periods for
# each exchange), so the answer is kept in memory this long.
PENDING_REFRESH = timedelta(minutes=30)
MAX_DAY_FAILURES = 3
# A day that failed ``MAX_DAY_FAILURES`` times is left alone this long and then tried
# again, so an exchange outage delays days but leaves no hole.
SKIP_FOR = timedelta(hours=24)
UNSCHEDULED = "no rows from either exchange on a scheduled trading day"
# A typhoon closes the market for a day or two. That many days in a row may be set aside
# without making the feed wait; more of them look like refused requests, which do wait.
MAX_CLOSURES_IN_A_ROW = 2

# Missing days, newest first, and when they were last read from ``fetch_coverage``.
_pending: list[date] = []
_pending_read: dict[str, datetime] = {}
# Failed tries of a day in this process, and until when a day is skipped.
_failures: dict[date, int] = {}
_skip_until: dict[date, datetime] = {}
# Days that were skipped once because both exchanges kept answering without rows although
# the calendar has them as trading days (typhoon closures are not in the calendar).
_unscheduled: set[date] = set()
# Days set aside that way since the last day that was stored.
_closure_run: list[date] = []


def reset_market_history_state() -> None:
    """Forget the in-memory pending days and failures (tests)."""
    _pending.clear()
    _pending_read.clear()
    _failures.clear()
    _skip_until.clear()
    _unscheduled.clear()
    _closure_run.clear()


def _skipped(day: date, now: datetime) -> bool:
    until = _skip_until.get(day)
    if until is None:
        return False
    if now < until:
        return True
    del _skip_until[day]
    return False


def _note_failure(day: date, reason: str, now: datetime) -> None:
    _failures[day] = _failures.get(day, 0) + 1
    if _failures[day] < MAX_DAY_FAILURES:
        logger.info("market history: %s not done: %s", day, reason)
        return
    del _failures[day]
    _skip_until[day] = now + SKIP_FOR
    logger.warning(
        "market history: leaving %s for %s after %s failures: %s",
        day,
        SKIP_FOR,
        MAX_DAY_FAILURES,
        reason,
    )


def _set_closure_aside(day: date, now: datetime) -> bool:
    """Leave a day both exchanges answered without rows; True when the feed should wait.

    The exchanges did answer, so asking again in ten minutes tells nothing new: the day is
    asked once more after ``SKIP_FOR`` and recorded as a holiday if it is still empty.
    """
    _failures.pop(day, None)
    _skip_until[day] = now + SKIP_FOR
    _unscheduled.add(day)
    _closure_run.append(day)
    logger.warning(
        "market history: leaving %s for %s: %s (%s in a row)",
        day,
        SKIP_FOR,
        UNSCHEDULED,
        len(_closure_run),
    )
    return len(_closure_run) > MAX_CLOSURES_IN_A_ROW


async def _fetch_day(
    repository: MarketSnapshotRepository,
    services: list[MarketSnapshotSyncService],
    day: date,
) -> tuple[int, str | None]:
    """``(stock rows stored, why the day is not done or None)``.

    Both exchanges are asked (only for what they still lack). No rows anywhere is a
    holiday and recorded for both; rows on one side only means the other answer was a
    failure, which is left unrecorded. On a day the calendar has as a trading day, "no rows
    anywhere" is not believed at once: the day has to come back that way again after it
    was left alone for ``SKIP_FOR`` (an unscheduled closure does, a refused request does not).
    """
    stored = 0
    problems: list[str] = []
    empty: list[MarketSnapshotSyncService] = []
    has_rows = False
    for service in services:
        try:
            # No ETF repair of neighbouring days: this feed's requests are the day's own.
            report = await service.sync(
                start=day,
                end=day,
                backfill_etfs=False,
                record_empty=False,
                require_complete=True,
            )
        except IncompleteMarketDay as exc:
            has_rows = True
            problems.append(str(exc))
            continue
        stored += report.market_observations_inserted
        key = day.isoformat()
        entry = (
            await repository.list_fetch_coverage(
                service.source, MARKET_STOCK_DATASET, service.market, [key]
            )
        ).get(key)
        if entry is not None and entry.status == "ok":
            has_rows = True
        elif report.periods_fetched:
            empty.append(service)
    if not has_rows:
        if empty and is_trading_day(day) and day not in _unscheduled:
            problems.append(f"{day}: {UNSCHEDULED}")
        else:
            for service in empty:
                await service.record_empty_day(day)
            _unscheduled.discard(day)
    else:
        problems.extend(
            f"{service.market} {day}: empty while the other exchange traded" for service in empty
        )
    return stored, "; ".join(problems) or None


async def _read_pending(
    repository: MarketSnapshotRepository, *, start: date, end: date, now: datetime
) -> list[date]:
    """Weekdays of ``start``..``end`` either exchange still has to fetch, newest first."""
    weekdays = [
        day
        for offset in range((end - start).days + 1)
        if (day := start + timedelta(days=offset)).weekday() < 5
    ]
    days: set[date] = set()
    for market in MARKET_CODES:
        days.update(
            await pending_snapshot_days(
                repository,
                source=MARKET_SOURCES[market],
                market=market,
                sibling=market_sibling(market),
                weekdays=weekdays,
                now=now,
            )
        )
    return sorted(days, reverse=True)


async def backfill_market_history(
    repository: MarketSnapshotRepository,
    twse: MarketSnapshotProvider,
    tpex: MarketSnapshotProvider,
    *,
    now: datetime,
    attempts: dict[str, datetime],
    history_start: date,
    lookback_days: int,
    days_per_tick: int,
    retry_after: timedelta,
) -> int:
    """Try up to ``days_per_tick`` of the newest missing old days; returns how many are done.

    An exchange error propagates (the day is not recorded) and the next try waits
    ``retry_after``; so does a run cancelled at the feed's time budget, so a hanging
    exchange is not asked again on every tick. A one-sided or incomplete answer does not
    raise, but also makes the next call wait ``retry_after``. A day without rows from either
    exchange on a scheduled trading day is set aside at once and the older days go on;
    only more than ``MAX_CLOSURES_IN_A_ROW`` such days in a row make the feed wait.
    """
    if trading_session_open(now):
        return 0
    failed_at = attempts.get(MARKET_HISTORY)
    if failed_at is not None and now - failed_at < retry_after:
        return 0
    end = now.astimezone(TAIPEI).date() - timedelta(days=lookback_days + 1)
    if end < history_start:
        return 0

    read_at = _pending_read.get(MARKET_HISTORY)
    if read_at is None or now - read_at >= PENDING_REFRESH:
        _pending[:] = await _read_pending(repository, start=history_start, end=end, now=now)
        _pending_read[MARKET_HISTORY] = now
    days = [
        day for day in _pending if history_start <= day <= end and not _skipped(day, now)
    ][:days_per_tick]
    if not days:
        return 0

    providers = {"TW": twse, "TWO": tpex}
    services = [
        MarketSnapshotSyncService(
            repository,
            providers[market],
            market=market,
            source=MARKET_SOURCES[market],
            sibling=market_sibling(market),
            clock=lambda: now,
        )
        for market in MARKET_CODES
    ]
    stored = 0
    done: list[date] = []
    waits = False
    for day in days:
        try:
            rows, problem = await _fetch_day(repository, services, day)
        except BaseException as exc:
            attempts[MARKET_HISTORY] = now
            _note_failure(day, repr(exc), now)
            raise
        stored += rows
        if problem is None:
            _pending.remove(day)
            _failures.pop(day, None)
            done.append(day)
            if rows:
                _closure_run.clear()
        elif problem == f"{day}: {UNSCHEDULED}":
            waits = _set_closure_aside(day, now) or waits
        else:
            _note_failure(day, problem, now)
            waits = True
    if waits:
        attempts[MARKET_HISTORY] = now
    else:
        attempts.pop(MARKET_HISTORY, None)
    skipped = sum(1 for day in _pending if _skipped(day, now))
    logger.info(
        "market history: done %s (%s stock rows), %s day(s) remaining, %s skipped",
        ", ".join(day.isoformat() for day in done) or "none",
        stored,
        len(_pending) - skipped,
        skipped,
    )
    return len(done)
