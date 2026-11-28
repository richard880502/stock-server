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

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_signal.domain.media import FeedState
from quant_signal.infrastructure.providers.news import RssFeedProvider
from quant_signal.settings import Settings

TAIPEI = ZoneInfo("Asia/Taipei")
# Network work stays out of the open and the close, when the realtime quote collector
# sharing this process needs the event loop and the upstream is busiest.
BLACKOUTS = ((time(8, 55), time(9, 10)), (time(13, 20), time(13, 40)))
SEARCH_STATE_URL = "search:google_news_rss"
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


def plan_polls(
    specs: list[FeedSpec],
    states: list[FeedState],
    now: datetime,
    settings: Settings,
) -> list[FeedSpec]:
    """Feeds to request right now: inside the Taipei window and outside the open/close, not
    blocked, last tried at least ``news_feed_poll_minutes`` ago, and never past the daily
    request budget (counted across all feeds)."""
    if not settings.news_feed_enabled or not in_poll_window(now, settings.news_feed_window):
        return []
    by_url = {s.url: s for s in states}
    today = now.astimezone(TAIPEI).date()
    budget = settings.news_feed_requests_per_day - requests_today(states, today)
    interval = timedelta(minutes=settings.news_feed_poll_minutes)
    due: list[FeedSpec] = []
    for spec in specs:
        state = by_url.get(spec.url)
        if state is not None:
            if state.blocked_until is not None and state.blocked_until > now:
                continue
            if state.last_attempt_at is not None and now - state.last_attempt_at < interval:
                continue
        if len(due) >= budget:
            break
        due.append(spec)
    return due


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
) -> FeedState:
    """The state after one request: counts it against today's budget, remembers validators
    on success and sets ``blocked_until`` on a refusal."""
    today = now.astimezone(TAIPEI).date()
    prior = state or FeedState(url=spec.url, source=spec.source)
    count = prior.requests_count + 1 if prior.requests_day == today else 1
    ok = status in ("ok", "not_modified")
    return prior.model_copy(
        update={
            "source": spec.source,
            "last_attempt_at": now.astimezone(UTC),
            "last_ok_at": now.astimezone(UTC) if ok else prior.last_ok_at,
            "last_status": status,
            "last_http": http,
            "last_items": items if ok else prior.last_items,
            "blocked_until": (now + backoff) if status == "blocked" else None,
            "etag": etag if ok else prior.etag,
            "last_modified": last_modified if ok else prior.last_modified,
            "requests_day": today,
            "requests_count": count,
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
