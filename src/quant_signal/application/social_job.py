"""The scheduled PTT Stock board job (群眾面): polite, bounded, resumable, idempotent.

Runs inside the ingest service next to the quote collector, a handful of times a day (default
09:40, 13:50, 18:10, 22:30 Taipei; never inside the 08:55-09:10 / 13:20-13:40 open and close
windows, whatever the setting says). One run:

1. reads the newest index page and walks backwards (at most ``max_pages``) until a page shows a
   post already stored; new posts are matched to listed symbols and stored with their index
   score; a known post whose score changed gets a new observation;
2. with the requests left in this run's share of the day's budget, reads the comment totals
   (推 / 噓 / →) of posts from the last 48 hours that name a listed stock, never-read first,
   newest first; a post is re-read at most every 12 hours.

Politeness is enforced here and in ``RequestGate``: one request at a time, >= 3 s apart, a hard
daily budget persisted through the run log, and on 403 / 429 / a challenge or age-confirmation
page / unexpected markup the run stops and ``blocked_until`` is stored (default 12 h): nothing
retries in a loop. A slot is attempted at most twice and never again once it succeeded.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from quant_signal.application.social_matching import PostMatcher, load_market_names
from quant_signal.domain.social import SocialObservation, SocialPost, SocialRun
from quant_signal.infrastructure.providers.ptt import (
    PttBlocked,
    PttBudgetExhausted,
    PttError,
    PttFetchError,
    PttMarkupError,
    RequestGate,
)

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")
QUIET_WINDOWS = ((time(8, 55), time(9, 10)), (time(13, 20), time(13, 40)))
SLOT_GRACE = timedelta(hours=3)  # a slot missed by more than this is skipped, not caught up
MAX_ATTEMPTS_PER_SLOT = 2
RETRY_AFTER = timedelta(minutes=30)
PUSH_WINDOW = timedelta(hours=48)
PUSH_REFRESH = timedelta(hours=12)
FETCH_KEY_RETENTION = timedelta(days=3)

OpenRepo = Callable[[], AbstractAsyncContextManager[Any]]
OpenClient = Callable[[RequestGate], AbstractAsyncContextManager[Any]]


@dataclass(frozen=True)
class SocialConfig:
    times: str = "09:40,13:50,18:10,22:30"
    daily_budget: int = 120
    interval_seconds: float = 3.0
    max_pages: int = 3
    title_retention_days: int = 30
    block_hours: float = 12.0


@dataclass
class SocialRunReport:
    slot: str | None = None
    skipped: str | None = None  # why nothing ran
    finished: bool = False  # the slot needs no further polling in this process
    ok: bool = False
    pages: int = 0
    new_posts: int = 0
    matched: int = 0
    pushes_read: int = 0
    requests: int = 0
    blocked: bool = False
    note: str | None = None
    symbols: list[str] = field(default_factory=list)


def in_quiet_window(moment: datetime) -> bool:
    clock = moment.astimezone(TAIPEI).time()
    return any(start <= clock <= end for start, end in QUIET_WINDOWS)


def configured_slots(times: str) -> list[time]:
    parsed: list[time] = []
    for stamp in (part.strip() for part in times.split(",") if part.strip()):
        hour, minute = (int(part) for part in stamp.split(":"))
        slot = time(hour, minute)
        if any(start <= slot <= end for start, end in QUIET_WINDOWS):
            continue  # the open/close windows are off limits whatever the setting says
        parsed.append(slot)
    return sorted(set(parsed))


def latest_due_slot(times: str, now: datetime) -> str | None:
    """The newest ``YYYY-MM-DD@HH:MM`` slot (Taipei) that has passed within the grace period."""
    local = now.astimezone(TAIPEI)
    due = [
        slot
        for slot in configured_slots(times)
        if timedelta(0) <= local - datetime.combine(local.date(), slot, TAIPEI) <= SLOT_GRACE
    ]
    return f"{local.date().isoformat()}@{max(due).strftime('%H:%M')}" if due else None


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time(0), TAIPEI).astimezone(UTC)


class _Stamps:
    """Strictly increasing timestamps, so two observations of one post never share a key."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._last: datetime | None = None

    def __call__(self) -> datetime:
        moment = self._clock().astimezone(UTC)
        if self._last is not None and moment <= self._last:
            moment = self._last + timedelta(microseconds=1)
        self._last = moment
        return moment


async def run_social_slot(
    open_repo: OpenRepo,
    open_client: OpenClient,
    config: SocialConfig,
    *,
    now: datetime,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    tick: Callable[[], float] | None = None,
) -> SocialRunReport:
    """Run the newest due slot once. ``clock`` (wall time), ``sleep`` and ``tick`` (monotonic
    seconds) are injectable so tests need no real waiting."""
    report = SocialRunReport(slot=latest_due_slot(config.times, now))
    if report.slot is None:
        report.skipped = "no slot due"
        return report
    if in_quiet_window(now):
        report.skipped = "open/close window"
        return report
    stamp = _Stamps(clock or (lambda: datetime.now(UTC)))
    started = stamp()
    slot = report.slot

    async with open_repo() as repo:
        blocked_until = await repo.social_blocked_until()
        if blocked_until is not None and now < blocked_until:
            report.skipped, report.finished = "blocked", True
            return report
        today = datetime.fromisoformat(slot.split("@")[0]).date()
        runs = await repo.social_runs(_day_start(today), _day_start(today + timedelta(days=1)))
        mine = [run for run in runs if run.slot == slot]
        if any(run.ok or run.blocked for run in mine) or len(mine) >= MAX_ATTEMPTS_PER_SLOT:
            report.skipped, report.finished = "slot already done", True
            return report
        if mine and now - max(run.finished_at for run in mine) < RETRY_AFTER:
            report.skipped = "waiting before a second attempt"
            return report
        spent = sum(run.requests for run in runs)
        done_slots = {run.slot for run in runs if run.ok or run.blocked}
        pending = [
            s
            for s in configured_slots(config.times)
            if f"{today.isoformat()}@{s.strftime('%H:%M')}" >= slot
            and f"{today.isoformat()}@{s.strftime('%H:%M')}" not in done_slots
        ]
        allowance = (config.daily_budget - spent) // max(len(pending), 1)
        if allowance < 1:
            report.skipped, report.finished = "daily budget used", True
            return report
        names = await load_market_names(repo)
    if not names:
        report.skipped = "no listed universe yet"
        return report

    gate_args: dict[str, Any] = {}
    if sleep is not None:
        gate_args["sleep"] = sleep
    if tick is not None:
        gate_args["clock"] = tick
    gate = RequestGate(allowance, config.interval_seconds, **gate_args)
    hold: timedelta | None = None
    try:
        async with open_client(gate) as client:
            await _read_index(open_repo, client, config, names, report, stamp)
            await _read_pushes(open_repo, client, report, stamp, now)
        report.ok = True
    except PttBlocked as error:
        hold = timedelta(hours=max(config.block_hours, error.hold_hours))
        report.blocked, report.note = True, error.reason
    except PttMarkupError as error:
        hold = timedelta(hours=config.block_hours)
        report.blocked, report.note = True, f"unexpected markup: {error}"
    except PttBudgetExhausted:
        report.ok = True  # the allowance was the limit, not a failure
    except PttFetchError as error:
        report.note = f"fetch failed: {error}"
    except PttError as error:  # pragma: no cover - defensive
        report.note = f"{type(error).__name__}: {error}"
    except Exception as error:
        logger.exception("social ptt run crashed")
        report.note = f"crashed: {type(error).__name__}"
    report.requests = gate.used
    finished = stamp()
    report.finished = report.ok or report.blocked
    async with open_repo() as repo:
        if hold is not None:
            await repo.set_social_blocked_until(finished + hold, finished)
        await repo.record_social_run(
            SocialRun(
                slot=slot,
                started_at=started,
                finished_at=finished,
                ok=report.ok,
                pages=report.pages,
                new_posts=report.new_posts,
                matched=report.matched,
                requests=report.requests,
                blocked=report.blocked,
                note=(report.note or "")[:200] or None,
            )
        )
    log = logger.warning if report.blocked else logger.info
    log(
        "social ptt slot %s: pages=%s new=%s matched=%s pushes_read=%s requests=%s blocked=%s%s",
        slot,
        report.pages,
        report.new_posts,
        report.matched,
        report.pushes_read,
        report.requests,
        report.blocked,
        f" ({report.note})" if report.note else "",
    )
    return report


class SocialRetention:
    """Clears stored titles after ``title_retention_days`` and post file names after 3 days,
    once per Taipei day. It runs on its own schedule from the worker's tick, whether or not the
    reader is enabled, blocked or has anything due: switching the layer off must not keep
    third-party titles forever."""

    def __init__(self) -> None:
        self.purged_on: date | None = None

    async def maybe_purge(self, open_repo: OpenRepo, config: SocialConfig, now: datetime) -> int:
        today = now.astimezone(TAIPEI).date()
        if self.purged_on == today:
            return 0
        retention = timedelta(days=config.title_retention_days)
        async with open_repo() as repo:
            cleared = await repo.purge_social_text(now - retention, now - FETCH_KEY_RETENTION)
        self.purged_on = today
        if cleared:
            logger.info("social ptt retention: %s titles cleared", cleared)
        return cleared


async def _read_index(
    open_repo: OpenRepo,
    client: Any,
    config: SocialConfig,
    names: dict[str, str],
    report: SocialRunReport,
    stamp: _Stamps,
) -> None:
    matcher = PostMatcher(names)  # both indexes once per run, not per title
    path: str | None = None
    while report.pages < config.max_pages:
        page = await client.fetch_index(path)
        report.pages += 1
        rows = [row for row in page.rows if not row.pinned]
        seen_at = stamp()
        async with open_repo() as repo:
            known = await repo.social_known_post_ids([row.post_id for row in rows])
            latest = await repo.social_latest(sorted(known))
            fresh: list[SocialPost] = []
            observations: list[SocialObservation] = []
            for row in rows:
                if row.post_id in known:
                    if latest.get(row.post_id) is None or (
                        latest[row.post_id].net_pushes != row.net_pushes
                    ):
                        observations.append(
                            SocialObservation(
                                post_id=row.post_id,
                                available_at=seen_at,
                                net_pushes=row.net_pushes,
                            )
                        )
                    continue
                symbols = matcher.match(row.title)
                fresh.append(
                    SocialPost(
                        post_id=row.post_id,
                        category=row.category,
                        title=row.title,
                        is_reply=row.is_reply,
                        posted_at=row.posted_at,
                        post_date=row.posted_at.astimezone(TAIPEI).date(),
                        symbols=symbols,
                        fetch_key=row.fetch_key,
                        first_seen_at=seen_at,
                        available_at=seen_at,
                        last_checked_at=seen_at,
                    )
                )
                observations.append(
                    SocialObservation(
                        post_id=row.post_id, available_at=seen_at, net_pushes=row.net_pushes
                    )
                )
            report.new_posts += await repo.add_social_posts(fresh)
            report.matched += sum(1 for post in fresh if post.symbols)
            report.symbols.extend(symbol for post in fresh for symbol in post.symbols)
            await repo.add_social_observations(observations)
            await repo.touch_social_posts(sorted(known), seen_at)
        if known or not page.previous_path:
            return  # reached what is already stored (or the oldest page)
        path = page.previous_path


async def _read_pushes(
    open_repo: OpenRepo,
    client: Any,
    report: SocialRunReport,
    stamp: _Stamps,
    now: datetime,
) -> None:
    async with open_repo() as repo:
        candidates = await repo.social_push_candidates(now - PUSH_WINDOW)
    due = [c for c in candidates if c.counts_at is None or now - c.counts_at >= PUSH_REFRESH]
    due.sort(key=lambda c: (c.counts_at is not None, -c.posted_at.timestamp()))
    for candidate in due:
        counts = await client.fetch_push_counts(candidate.fetch_key)
        if counts is None:
            continue
        async with open_repo() as repo:
            await repo.add_social_observations(
                [
                    SocialObservation(
                        post_id=candidate.post_id,
                        available_at=stamp(),
                        pushes=counts.pushes,
                        boos=counts.boos,
                        arrows=counts.arrows,
                    )
                ]
            )
        report.pushes_read += 1
