"""Which feeds to read, when, and within what budget (pure decisions, no network).

The default list (``Settings.news_default_feeds``) was verified live on 2026-11-29 against
each publisher's robots.txt and RSS terms. 中央社 (RSS page: personal and non-profit
non-commercial use, attribution, headline/lead/link only) and 自由時報 (RSS page: non-commercial
use with attribution) allow headline use for non-commercial purposes; Yahoo (service terms,
RSS clause: display unmodified with source and link, no ads) allows display. If the site is
run commercially each publisher must agree: a feed is switched off by host in
``news_feed_disabled_hosts`` — no code change.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_signal.domain.media import FeedState
from quant_signal.domain.regulator import host_is_fsc
from quant_signal.infrastructure.providers.news import RssFeedProvider
from quant_signal.settings import Settings

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")
# Network work stays out of the open and the close, when the realtime quote collector
# sharing this process needs the event loop and the upstream is busiest.
BLACKOUTS = ((time(8, 55), time(9, 10)), (time(13, 20), time(13, 40)))
SEARCH_STATE_URL = "search:google_news_rss"
# Column widths of ``news_feed_state.etag`` / ``last_modified``: a longer validator is dropped
# (the next poll is simply unconditional) instead of failing the state write.
ETAG_MAX = 200
LAST_MODIFIED_MAX = 64
# A feed that keeps failing is retried after 1, 2, 4 ... poll intervals, never less often
# than once a day.
MAX_RETRY_DELAY = timedelta(days=1)
# Human-readable publisher names for the default feeds, keyed by publisher host.
PUBLISHER_NAMES = {
    "cna.com.tw": "中央社",
    "news.ltn.com.tw": "自由時報",
    "tw.yahoo.com": "Yahoo奇摩",
}


@dataclass(frozen=True)
class FeedSpec:
    url: str
    source: str
    host: str


def _csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def host_matches(host: str, blocked: str) -> bool:
    host, blocked = host.lower(), blocked.lower().lstrip(".")
    return host == blocked or host.endswith(f".{blocked}")


def feed_disabled(spec: FeedSpec, disabled_hosts: list[str]) -> bool:
    """A feed is off when its own host or its publisher host matches a disabled host."""
    publisher = spec.source.removeprefix("rss:")
    return any(host_matches(spec.host, d) or host_matches(publisher, d) for d in disabled_hosts)


def resolve_feeds(settings: Settings) -> list[FeedSpec]:
    """Default feeds merged with ``NEWS_FEED_URLS`` (duplicates dropped, order kept), minus
    the switched-off hosts."""
    from urllib.parse import urlsplit

    seen: set[str] = set()
    specs: list[FeedSpec] = []
    disabled = _csv(settings.news_feed_disabled_hosts)
    for url in [*_csv(settings.news_default_feeds), *_csv(settings.news_feed_urls)]:
        if url in seen:
            continue
        seen.add(url)
        spec = FeedSpec(
            url=url,
            source=RssFeedProvider.source_for(url),
            host=(urlsplit(url).hostname or "").lower(),
        )
        if host_is_fsc(spec.host):
            # official notices have their own reader; they never enter the media items
            logger.warning("ignoring feed %s: the commission's feeds are not media feeds", url)
            continue
        if not feed_disabled(spec, disabled):
            specs.append(spec)
    return specs


def in_blackout(now: datetime) -> bool:
    local = now.astimezone(TAIPEI).time()
    return any(start <= local < end for start, end in BLACKOUTS)


def in_poll_window(now: datetime, window: str) -> bool:
    start_text, end_text = window.split("-")
    start = time(*(int(p) for p in start_text.split(":")))
    end = time(*(int(p) for p in end_text.split(":")))
    local = now.astimezone(TAIPEI).time()
    return start <= local < end and not in_blackout(now)


def requests_today(states: list[FeedState], today: date) -> int:
    return sum(s.requests_count for s in states if s.requests_day == today)


@dataclass(frozen=True)
class PollPolicy:
    """When and how often a family of feeds may be requested."""

    enabled: bool
    window: str
    poll_minutes: int
    requests_per_day: int


def media_policy(settings: Settings) -> PollPolicy:
    return PollPolicy(
        settings.news_feed_enabled,
        settings.news_feed_window,
        settings.news_feed_poll_minutes,
        settings.news_feed_requests_per_day,
    )


def plan_polls(
    specs: list[FeedSpec],
    states: list[FeedState],
    now: datetime,
    settings: Settings,
    policy: PollPolicy | None = None,
) -> list[FeedSpec]:
    """Feeds to request right now: inside the Taipei window and outside the open/close, not
    blocked, last tried at least one poll interval ago, and never past the daily request
    budget (counted across the ``states`` given, i.e. one family of feeds). ``policy`` is the
    media feeds' by default."""
    policy = policy or media_policy(settings)
    if not policy.enabled or not in_poll_window(now, policy.window):
        return []
    by_url = {s.url: s for s in states}
    today = now.astimezone(TAIPEI).date()
    budget = policy.requests_per_day - requests_today(states, today)
    interval = timedelta(minutes=policy.poll_minutes)
    due: list[FeedSpec] = []
    for spec in specs:
        state = by_url.get(spec.url)
        if state is not None:
            if state.blocked_until is not None and state.blocked_until > now:
                continue
            if state.last_attempt_at is not None and now - state.last_attempt_at < interval:
                continue
            if state.retry_after is not None and state.retry_after > now:
                continue
        if len(due) >= budget:
            break
        due.append(spec)
    return due


def _validator(value: str | None, limit: int) -> str | None:
    return value if value is not None and len(value) <= limit else None


def charge_attempt(state: FeedState | None, spec: FeedSpec, now: datetime) -> FeedState:
    """The state *before* a request: the request is counted against today's budget and the
    attempt time is set, so it is saved before the network is touched and a failure after it
    (even failing to save the outcome) can never turn into a poll every minute."""
    today = now.astimezone(TAIPEI).date()
    prior = state or FeedState(url=spec.url, source=spec.source)
    count = prior.requests_count + 1 if prior.requests_day == today else 1
    return prior.model_copy(
        update={
            "source": spec.source,
            "last_attempt_at": now.astimezone(UTC),
            "requests_day": today,
            "requests_count": count,
            "etag": _validator(prior.etag, ETAG_MAX),
            "last_modified": _validator(prior.last_modified, LAST_MODIFIED_MAX),
        }
    )


def after_attempt(
    state: FeedState | None,
    spec: FeedSpec,
    now: datetime,
    *,
    status: str,
    http: int | None,
    items: int,
    etag: str | None,
    last_modified: str | None,
    backoff: timedelta,
    interval: timedelta = timedelta(minutes=30),
    charged: bool = False,
) -> FeedState:
    """The state after one request: counts it against today's budget (unless
    ``charge_attempt`` already did), remembers validators on success (dropping any too long
    to store) and backs off on failure: a refusal for ``backoff``, any other failure for one
    poll ``interval``, both doubling with every consecutive failure up to a day."""
    prior = state or FeedState(url=spec.url, source=spec.source)
    if not charged:
        prior = charge_attempt(prior, spec, now)
    ok = status in ("ok", "not_modified")
    streak = 0 if ok else prior.error_streak + 1
    retry_after: datetime | None = None
    blocked_until: datetime | None = None
    if status == "blocked":
        delay = min(backoff * 2 ** (streak - 1), max(backoff, MAX_RETRY_DELAY))
        blocked_until = retry_after = now + delay
    elif not ok:
        retry_after = now + min(interval * 2 ** (streak - 1), MAX_RETRY_DELAY)
    stamp = now.astimezone(UTC)
    return prior.model_copy(
        update={
            "source": spec.source,
            "last_attempt_at": stamp,
            "last_ok_at": stamp if ok else prior.last_ok_at,
            "first_ok_at": prior.first_ok_at or (stamp if ok else None),
            "last_status": status,
            "last_http": http,
            "last_items": items if ok else prior.last_items,
            "blocked_until": blocked_until,
            "error_streak": streak,
            "retry_after": retry_after,
            "etag": _validator(etag, ETAG_MAX) if ok else prior.etag,
            "last_modified": _validator(last_modified, LAST_MODIFIED_MAX)
            if ok
            else prior.last_modified,
        }
    )


def display_source(source: str) -> str:
    """``rss:cna.com.tw`` -> ``中央社 (cna.com.tw)``: the publisher's name plus its host, as the
    RSS terms ask for attribution. Other sources are shown as they are."""
    if not source.startswith("rss:"):
        return source
    host = source.removeprefix("rss:")
    name = PUBLISHER_NAMES.get(host)
    return f"{name} ({host})" if name else host


def ai_input_allowed(source: str, allowed_hosts: list[str]) -> bool:
    """May a headline from this source be placed in an AI prompt? Only feed sources whose
    publisher host is listed in ``news_feed_ai_input_hosts``."""
    if not source.startswith("rss:"):
        return False
    host = source.removeprefix("rss:")
    return any(host_matches(host, allowed) for allowed in allowed_hosts)
