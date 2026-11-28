"""Scheduled refresh of the international linkage datasets (sync worker tick).

What Taiwan's open reacts to is decided after 13:30 Taipei: the TAIFEX night session, the US
close, USD/TWD. Each dataset has its own coverage (``fetch_coverage``, one period per expected
date) and its own "when can it exist" rule:

- ``tx_night`` (TAIFEX): the night session booked under trading date D ends 05:00 on the
  calendar day after the previous trading day (Friday's night session ends Saturday 05:00 and
  belongs to Monday). Polled from 05:30 Taipei, never while TAIFEX's own reports are being
  published (08:30-15:30 on session days), at most every ``retry_after`` until the row is there.
- ``vix`` (Cboe), ``nasdaq100`` / ``sp500`` (FRED): a US session closes 04:00/05:00 Taipei
  (earlier on early-close days). The measured publication lags are 8 h (Cboe), ~11 h (FRED
  Nasdaq-100) and more than 21 h (FRED S&P 500), so a session is polled from 30 minutes after
  its close, at most every ``retry_after``, and given up (recorded ``empty``) once the series'
  documented lag plus twelve hours have passed. Later fetches still store a late-arriving row
  because every request returns the whole recent window.
- ``usdtwd`` (TAIFEX OpenAPI): from 15:30 on a session day.

A weekend or holiday expects nothing new, so nothing is requested (a US holiday is no wanted
date at all; the weekend night session of Monday is fetched once on Saturday morning).
Back-fill covers the last ``backfill_sessions`` (<= 60) expected dates, newest first, in the
same one-request-per-dataset passes, and never while the Taiwan session is running (09:00 -
13:30). Failures are logged, remembered and retried after ``retry_after``; nothing raises into
the price sync, and TAIFEX's "blocked" answer ends the TAIFEX part of the pass for the tick.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.derivatives_data import Fetcher, is_session
from quant_signal.application.publication_time import publication_moment, stamp_available_at
from quant_signal.domain.international import NIGHT_SERIES, InternationalPoint
from quant_signal.domain.models import FetchCoverage
from quant_signal.infrastructure.providers import international as src
from quant_signal.infrastructure.providers.international import InternationalBlocked
from quant_signal.infrastructure.providers.taifex import TaifexBlocked, TaifexRangeRefused

logger = logging.getLogger(__name__)

SOURCE = "international"
RETRY_AFTER = timedelta(minutes=30)
TAIFEX_BLOCKED = "international:taifex-blocked"
NY = ZoneInfo("America/New_York")

NIGHT_END_CLOCK = time(5, 0)
# The night row is polled from 05:30; stamped no later than 06:00 when it is back-filled.
NIGHT_POLL_AFTER = timedelta(minutes=30)
NIGHT_PUBLISHED_AFTER = timedelta(hours=1)
FX_POLL_FROM = time(15, 30)
FX_PUBLISHED = time(18, 0)
US_POLL_AFTER_CLOSE = timedelta(minutes=30)
# Documented upper bound of the publication lag after the US close, per series (measured:
# Cboe ~8 h, FRED Nasdaq-100 ~10.6 h, FRED S&P 500 > 21 h, so 36 h is an assumption). A
# back-filled row is stamped at close + lag, a live row when it was first fetched.
US_LAG = {
    "vix": timedelta(hours=12),
    "nasdaq100": timedelta(hours=24),
    "sp500": timedelta(hours=36),
}
US_RETRY_FACTOR = 4  # 2 h between looks at a late US row with the default 30 min
GIVE_UP_AFTER = timedelta(hours=12)  # beyond the documented lag: an absent day is "empty"
TAIFEX_QUIET_START = time(8, 30)
TAIFEX_QUIET_END = time(15, 30)
SESSION_START, SESSION_END = time(9, 0), time(13, 30)


# --- calendars ------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _us_calendar() -> Any | None:
    try:
        import exchange_calendars as xcals

        return xcals.get_calendar("XNYS")
    except Exception:  # pragma: no cover - the weekday fallback below still works
        logger.warning("XNYS calendar unavailable; using weekdays as US sessions")
        return None


def is_us_session(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    calendar = _us_calendar()
    if calendar is None:
        return True
    try:
        import pandas as pd

        return bool(calendar.is_session(pd.Timestamp(day)))
    except Exception:  # outside the calendar's range
        return True


def us_close(day: date) -> datetime:
    """The close of the US session ``day`` (16:00 New York, earlier on half days), in UTC."""
    calendar = _us_calendar()
    if calendar is not None:
        try:
            import pandas as pd

            return calendar.session_close(pd.Timestamp(day)).to_pydatetime().astimezone(UTC)
        except Exception:  # outside the calendar's range
            pass
    return datetime.combine(day, time(16, 0), NY).astimezone(UTC)


def previous_session(day: date) -> date:
    candidate = day - timedelta(days=1)
    for _ in range(15):
        if is_session(candidate):
            return candidate
        candidate -= timedelta(days=1)
    return day - timedelta(days=1)


def night_end(day: date) -> datetime:
    """When the night session booked under Taiwan trading date ``day`` ended (05:00 Taipei on
    the calendar day after the previous trading day), in UTC."""
    end = previous_session(day) + timedelta(days=1)
    return datetime.combine(end, NIGHT_END_CLOCK, TAIPEI).astimezone(UTC)


def night_publication(day: date) -> datetime:
    return night_end(day) + NIGHT_PUBLISHED_AFTER


def fx_publication(day: date) -> datetime:
    return publication_moment(day, FX_PUBLISHED)


def us_publication(series: str) -> Callable[[date], datetime]:
    return lambda day: us_close(day) + US_LAG[series]


# --- which dates are expected ----------------------------------------------------------------


def _newest(
    candidates: Callable[[date], bool], ready: Callable[[date], bool], upto: date, count: int
) -> list[date]:
    """The newest ``count`` dates (<= ``upto``, oldest first) that pass both predicates."""
    days: list[date] = []
    day = upto
    for _ in range(count * 3 + 20):
        if candidates(day) and ready(day):
            days.append(day)
            if len(days) == count:
                break
        day -= timedelta(days=1)
    return sorted(days)


def night_dates(now: datetime, count: int) -> list[date]:
    today = now.astimezone(TAIPEI).date()
    return _newest(
        is_session,
        lambda d: night_end(d) + NIGHT_POLL_AFTER <= now,
        today + timedelta(days=5),
        count,
    )


def us_dates(now: datetime, count: int) -> list[date]:
    today = now.astimezone(UTC).date()
    return _newest(is_us_session, lambda d: us_close(d) + US_POLL_AFTER_CLOSE <= now, today, count)


def fx_dates(now: datetime, count: int) -> list[date]:
    local = now.astimezone(TAIPEI)
    upto = local.date() if local.time() >= FX_POLL_FROM else local.date() - timedelta(days=1)
    return _newest(is_session, lambda d: True, upto, count)


def expected_date(series: str, at: datetime) -> date | None:
    """The newest trade date whose value should exist at ``at`` (its publication has passed)."""
    local = at.astimezone(TAIPEI).date()
    if series in NIGHT_SERIES:
        found = _newest(is_session, lambda d: night_publication(d) <= at, local + timedelta(5), 1)
    elif series in US_LAG:
        publication = us_publication(series)
        found = _newest(is_us_session, lambda d: publication(d) <= at, at.astimezone(UTC).date(), 1)
    elif series == "usdtwd":
        found = _newest(is_session, lambda d: fx_publication(d) <= at, local, 1)
    else:
        found = []
    return found[-1] if found else None


@dataclass(frozen=True)
class Dataset:
    name: str
    host: str  # "taifex" or "us"
    wanted: Callable[[datetime, int], list[date]]
    # After this moment a still-missing day is recorded "empty" instead of being polled.
    live_until: Callable[[date], datetime]
    # Fetch the source for ``missing`` (newest chunk) and return the parsed points.
    fetch: Callable[[list[date]], Awaitable[list[InternationalPoint]]]
    chunk_days: int | None = None  # longest span one request may cover
    # Only rows on days this accepts are stored (the US feeds carry rows for market holidays).
    valid_day: Callable[[date], bool] | None = None
    # The retry delay is this many times the base one: the US sources lag by many hours, so
    # asking every 30 minutes would be a hundred requests for one late row.
    retry_factor: int = 1


def build_datasets(taifex: Fetcher, us: Fetcher, enabled: dict[str, bool]) -> list[Dataset]:
    async def fetch_night(missing: list[date]) -> list[InternationalPoint]:
        form = src.night_form(min(missing), max(missing))
        text = src.tx.ensure_download(
            await taifex.fetch(src.TAIFEX_NIGHT_URL, form), src.TAIFEX_NIGHT_URL, form
        )
        return src.parse_night_sessions(text, night_publication)

    async def fetch_fx(missing: list[date]) -> list[InternationalPoint]:
        return src.parse_taifex_fx(await taifex.fetch(src.TAIFEX_FX_URL), fx_publication)

    async def fetch_vix(missing: list[date]) -> list[InternationalPoint]:
        return src.parse_cboe_vix(await us.fetch(src.CBOE_VIX_URL), us_publication("vix"))

    def fred(series: str) -> Callable[[list[date]], Awaitable[list[InternationalPoint]]]:
        async def fetch(missing: list[date]) -> list[InternationalPoint]:
            url = src.fred_url(series, min(missing) - timedelta(days=4))
            return src.parse_fred_csv(await us.fetch(url), series, us_publication(series))

        return fetch

    def live(publication: Callable[[date], datetime]) -> Callable[[date], datetime]:
        return lambda day: publication(day) + GIVE_UP_AFTER

    datasets = [
        Dataset(
            "tx_night",
            "taifex",
            night_dates,
            lambda d: night_end(d) + timedelta(hours=30),
            fetch_night,
            src.NIGHT_CHUNK_DAYS,
        ),
        Dataset(
            "usdtwd",
            "taifex",
            fx_dates,
            lambda d: fx_publication(d) + timedelta(hours=24),
            fetch_fx,
        ),
        Dataset(
            "vix",
            "us",
            us_dates,
            live(us_publication("vix")),
            fetch_vix,
            None,
            is_us_session,
            US_RETRY_FACTOR,
        ),
        Dataset(
            "nasdaq100",
            "us",
            us_dates,
            live(us_publication("nasdaq100")),
            fred("nasdaq100"),
            None,
            is_us_session,
            US_RETRY_FACTOR,
        ),
        Dataset(
            "sp500",
            "us",
            us_dates,
            live(us_publication("sp500")),
            fred("sp500"),
            None,
            is_us_session,
            US_RETRY_FACTOR,
        ),
    ]
    return [dataset for dataset in datasets if enabled.get(dataset.name, True)]


# --- the pass ---------------------------------------------------------------------------------


async def _rollback(repository: Any) -> None:
    rollback = getattr(getattr(repository, "session", None), "rollback", None)
    if rollback is not None:  # a failed statement poisons the shared session
        await rollback()


def _in_taiwan_session(local: datetime) -> bool:
    return is_session(local.date()) and SESSION_START <= local.time() < SESSION_END


def _taifex_quiet(local: datetime) -> bool:
    return is_session(local.date()) and TAIFEX_QUIET_START <= local.time() < TAIFEX_QUIET_END


async def _refresh_dataset(
    repository: Any, dataset: Dataset, *, moment: datetime, backfill_sessions: int
) -> tuple[int, bool, bool]:
    """Fetch what one dataset is missing.

    Returns (rows written, a live day is still pending, whether a request was made)."""
    wanted = dataset.wanted(moment, max(backfill_sessions, 1))
    done = await repository.list_fetch_coverage(
        SOURCE, dataset.name, "*", [day.isoformat() for day in wanted]
    )
    missing = [day for day in wanted if day.isoformat() not in done]
    live_days = {day for day in missing if moment < dataset.live_until(day)}
    if _in_taiwan_session(moment.astimezone(TAIPEI)):
        missing = [day for day in missing if day in live_days]  # no back-fill during the session
    if backfill_sessions <= 0:
        missing = [day for day in missing if day in live_days]
    if not missing:
        return 0, False, False
    if dataset.chunk_days is not None:
        newest = max(missing)
        missing = [day for day in missing if (newest - day).days <= dataset.chunk_days]
    points = [
        point.model_copy(update={"available_at": stamp_available_at(point.available_at, moment)})
        for point in await dataset.fetch(missing)
        # chunked downloads store exactly the chunk; whole-window files store everything in
        # the 60-session window, so a late row for an already "empty" day is still kept
        if point.trade_date >= (min(missing) if dataset.chunk_days else min(wanted))
        and (dataset.chunk_days is None or point.trade_date <= max(missing))
        and (dataset.valid_day is None or dataset.valid_day(point.trade_date))
    ]
    written = await repository.upsert_international_points(points) if points else 0
    got = {point.trade_date for point in points}
    results: dict[date, int] = {}
    pending = False
    for day in missing:
        if day in got:
            results[day] = 1
        elif day in live_days:
            pending = True  # not published yet: ask again later
        else:
            results[day] = 0  # finished day the source has nothing for (holiday, no session)
    await repository.record_fetch_coverage(
        [
            FetchCoverage(
                source=SOURCE,
                dataset=dataset.name,
                symbol="*",
                period=day.isoformat(),
                status="ok" if rows else "empty",
                row_count=rows,
                fetched_at=moment,
            )
            for day, rows in results.items()
        ]
    )
    logger.info(
        "international %s %s..%s: %s rows, %s new%s",
        dataset.name,
        min(missing),
        max(missing),
        len(points),
        written,
        ", live day pending" if pending else "",
    )
    return written, pending, True


async def refresh_international_data(
    repository: Any,
    taifex: Fetcher,
    us: Fetcher,
    *,
    now: datetime | None = None,
    attempts: dict[str, datetime] | None = None,
    enabled: dict[str, bool] | None = None,
    backfill_sessions: int = 60,
    request_budget: int = 5,
    retry_after: timedelta = RETRY_AFTER,
) -> dict[str, int]:
    """Run what is due; returns rows written per dataset. Never raises per-dataset errors."""
    moment = now or datetime.now(UTC)
    local = moment.astimezone(TAIPEI)
    failures = attempts if attempts is not None else {}
    written: dict[str, int] = {}
    backfill_sessions = min(backfill_sessions, 60)

    def throttled(name: str, factor: int = 1) -> bool:
        failed_at = failures.get(name)
        return failed_at is not None and moment - failed_at < retry_after * factor

    taifex_blocked = throttled(TAIFEX_BLOCKED) or _taifex_quiet(local)
    budget = request_budget
    for dataset in build_datasets(taifex, us, enabled or {}):
        if budget <= 0:
            break
        if throttled(dataset.name, dataset.retry_factor) or (
            dataset.host == "taifex" and taifex_blocked
        ):
            continue
        try:
            new, pending, requested = await _refresh_dataset(
                repository, dataset, moment=moment, backfill_sessions=backfill_sessions
            )
        except TaifexBlocked:
            failures[TAIFEX_BLOCKED] = moment
            taifex_blocked = True
            logger.warning("TAIFEX refused or did not answer (%s); backing off", dataset.name)
            await _rollback(repository)
            budget -= 1
            continue
        except TaifexRangeRefused as exc:
            failures[dataset.name] = moment
            logger.warning(
                "TAIFEX refused the %s query (HTML instead of CSV): %s", dataset.name, exc
            )
            await _rollback(repository)
            budget -= 1
            continue
        except InternationalBlocked as exc:
            failures[dataset.name] = moment
            logger.warning("international %s unavailable: %s", dataset.name, exc)
            await _rollback(repository)
            budget -= 1
            continue
        except Exception:
            failures[dataset.name] = moment
            logger.exception("international refresh failed: %s", dataset.name)
            await _rollback(repository)
            budget -= 1
            continue
        budget -= int(requested)
        if new:
            written[dataset.name] = new
        if pending:
            failures[dataset.name] = moment  # published later: look again after the retry delay
        else:
            failures.pop(dataset.name, None)
    if not taifex_blocked:
        failures.pop(TAIFEX_BLOCKED, None)
    return written
