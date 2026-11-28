"""Whole-feed parsing, the polite conditional client, and the poll schedule (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from quant_signal.application.news_feeds import (
    FeedSpec,
    after_attempt,
    feed_disabled,
    in_blackout,
    in_poll_window,
    plan_polls,
    resolve_feeds,
)
from quant_signal.domain.media import FeedState
from quant_signal.infrastructure.providers.news import (
    FeedBlocked,
    FeedError,
    FeedHttpError,
    RssFeedProvider,
    decode_feed,
    looks_like_challenge,
    parse_feed,
)
from quant_signal.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures" / "news"
FETCHED = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def taipei(hour: int, minute: int = 0, day: int = 30) -> datetime:
    """A Monday 2026-11-30 Taipei wall-clock time as an aware UTC datetime."""
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC) - timedelta(hours=8)


# --- real trimmed fixtures, one per accepted feed -------------------------------------------


@pytest.mark.parametrize(
    ("name", "url", "source", "count"),
    [
        (
            "cna_finance.xml",
            "https://feeds.feedburner.com/rsscna/finance",
            "rss:cna.com.tw",
            4,
        ),
        (
            "cna_technology.xml",
            "https://feeds.feedburner.com/rsscna/technology",
            "rss:cna.com.tw",
            1,
        ),
        ("ltn_business.xml", "https://news.ltn.com.tw/rss/business.xml", "rss:news.ltn.com.tw", 5),
        (
            "yahoo_tw_market.xml",
            "https://tw.stock.yahoo.com/rss?category=tw-market",
            "rss:tw.yahoo.com",
            7,
        ),
        (
            "yahoo_news_finance.xml",
            "https://tw.news.yahoo.com/rss/finance",
            "rss:tw.yahoo.com",
            6,
        ),
    ],
)
def test_accepted_feeds_parse_with_real_dates_and_titles(name, url, source, count) -> None:
    items = parse_feed(fixture(name), source=RssFeedProvider.source_for(url), fetched_at=FETCHED)
    assert len(items) == count
    assert {item.source for item in items} == {source}
    assert all(item.headline.strip() and item.url.startswith("https://") for item in items)
    assert all(item.published_at.tzinfo is not None for item in items)
    assert all(item.published_at <= FETCHED for item in items)


def test_source_names_collapse_syndication_and_subdomains() -> None:
    assert RssFeedProvider.source_for("https://feeds.feedburner.com/rsscna/finance") == (
        "rss:cna.com.tw"
    )
    assert RssFeedProvider.source_for("https://tw.stock.yahoo.com/rss") == "rss:tw.yahoo.com"
    assert RssFeedProvider.source_for("https://tw.news.yahoo.com/rss/finance") == "rss:tw.yahoo.com"
    assert RssFeedProvider.source_for("https://news.ltn.com.tw/rss/x.xml") == "rss:news.ltn.com.tw"
    assert RssFeedProvider.source_for("https://example.test/f.xml") == "rss:example.test"


def test_yahoo_gmt_dates_and_ltn_cdata_titles() -> None:
    yahoo = parse_feed(
        fixture("yahoo_tw_market.xml"), source="rss:tw.yahoo.com", fetched_at=FETCHED
    )
    assert yahoo[0].published_at == datetime(2026, 11, 28, 15, 15, 29, tzinfo=UTC)
    ltn = parse_feed(fixture("ltn_business.xml"), source="rss:news.ltn.com.tw", fetched_at=FETCHED)
    assert ltn[0].headline.startswith("台積電名次曝光")
    assert ltn[0].published_at == datetime(2026, 11, 28, 6, 39, tzinfo=UTC)  # 14:39 +0800


def test_missing_date_and_missing_link_items_are_dropped() -> None:
    xml = (
        '<rss version="2.0"><channel><link>https://x.test/</link>'
        "<item><title>no date</title><link>https://x.test/1</link></item>"
        "<item><title>no link</title><pubDate>Sat, 28 Nov 2026 22:05:00 +0800</pubDate></item>"
        "<item><title>ok</title><link>https://x.test/3</link>"
        "<pubDate>Sat, 28 Nov 2026 22:05:00 +0800</pubDate></item>"
        "</channel></rss>"
    )
    assert [i.headline for i in parse_feed(xml, source="s", fetched_at=FETCHED)] == ["ok"]


def test_relative_links_resolve_against_the_channel_and_entities_decode() -> None:
    xml = (
        '<rss version="2.0"><channel><link>https://x.test/list/</link>'
        "<item><title>鴻海 &amp;amp; 台積電 &lt;b&gt;漲&lt;/b&gt;</title><link>/news/1.html</link>"
        "<pubDate>Sat, 28 Nov 2026 22:05:00 +0800</pubDate></item>"
        "</channel></rss>"
    )
    [item] = parse_feed(xml, source="s", fetched_at=FETCHED)
    assert item.url == "https://x.test/news/1.html"
    assert item.headline == "鴻海 & 台積電 <b>漲</b>"


def test_future_publish_time_is_clamped_to_the_fetch_time() -> None:
    xml = (
        '<rss version="2.0"><channel><item><title>t</title><link>https://x.test/1</link>'
        "<pubDate>Mon, 30 Nov 2026 22:05:00 +0800</pubDate></item></channel></rss>"
    )
    [item] = parse_feed(xml, source="s", fetched_at=FETCHED)
    assert item.published_at == FETCHED


def test_doctype_entity_and_size_guards_still_hold() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel/></rss>'
    with pytest.raises(FeedError):
        parse_feed(bomb, source="s", fetched_at=FETCHED)


def test_decode_feed_handles_bom_prolog_and_header_charsets() -> None:
    title = "台積電法說"
    big5 = f'<?xml version="1.0" encoding="big5"?><t>{title}</t>'.encode("big5")
    assert title in decode_feed(big5, "utf-8")  # the prolog wins over a wrong header
    utf8_bom = b"\xef\xbb\xbf" + f"<t>{title}</t>".encode()
    assert decode_feed(utf8_bom).startswith("<t>")
    header_only = f"<t>{title}</t>".encode("big5")
    assert title in decode_feed(header_only, "big5")
    assert decode_feed(b"<t>\xff\xfe</t>", "no-such-charset").startswith("<t>")


def test_challenge_pages_are_recognised() -> None:
    page = b"<!DOCTYPE html><html><head><title>Just a moment...</title></head></html>"
    assert looks_like_challenge(page)
    assert not looks_like_challenge(b'<?xml version="1.0"?><rss/>')


# --- the conditional, polite client --------------------------------------------------------


def provider_with(handler) -> RssFeedProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return RssFeedProvider([], client=client)


async def test_poll_sends_validators_and_a_304_costs_nothing() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=fixture("ltn_business.xml").encode(),
            headers={"etag": '"v1"', "last-modified": "Sat, 28 Nov 2026 15:00:00 GMT"},
        )

    async with provider_with(handler) as provider:
        first = await provider.poll("https://news.ltn.com.tw/rss/business.xml")
        assert len(first.items) == 5 and first.etag == '"v1"' and not first.not_modified
        second = await provider.poll(
            "https://news.ltn.com.tw/rss/business.xml",
            etag=first.etag,
            last_modified=first.last_modified,
        )
    assert second.not_modified and second.items == []
    assert seen[1].headers["if-none-match"] == '"v1"'
    assert seen[1].headers["if-modified-since"] == "Sat, 28 Nov 2026 15:00:00 GMT"
    assert seen[0].headers["user-agent"] == "research-reader/1.0 (rss; low volume)"


@pytest.mark.parametrize("status", [403, 429])
async def test_refusals_raise_blocked_and_are_not_retried(status) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status)

    async with provider_with(handler) as provider:
        with pytest.raises(FeedBlocked) as raised:
            await provider.poll("https://x.test/f.xml")
    assert raised.value.http == status and len(calls) == 1


async def test_challenge_page_with_status_200_is_a_block_and_500_is_an_error() -> None:
    page = b"<!DOCTYPE html><html><title>Just a moment...</title></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/boom":
            return httpx.Response(500)
        return httpx.Response(200, content=page, headers={"content-type": "text/html"})

    async with provider_with(handler) as provider:
        with pytest.raises(FeedBlocked):
            await provider.poll("https://x.test/f.xml")
        with pytest.raises(FeedHttpError):
            await provider.poll("https://x.test/boom")


async def test_oversized_body_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 10))

    async with provider_with(handler) as provider:
        with pytest.raises(FeedError):
            await provider.poll("https://x.test/f.xml")


# --- schedule: window, open/close, budget, backoff, kill switch ------------------------------


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_default_feeds_merge_with_env_urls_without_duplicates() -> None:
    urls = [s.url for s in resolve_feeds(settings())]
    assert len(urls) == 5 and len({RssFeedProvider.source_for(u) for u in urls}) == 3
    merged = settings(
        news_feed_urls="https://example.test/a.xml,https://news.ltn.com.tw/rss/business.xml"
    )
    urls = [s.url for s in resolve_feeds(merged)]
    assert urls[-1] == "https://example.test/a.xml" and len(urls) == 6


def test_kill_switch_by_host_matches_feed_and_publisher_hosts() -> None:
    all_feeds = resolve_feeds(settings())
    assert {s.source for s in resolve_feeds(settings(news_feed_disabled_hosts="cna.com.tw"))} == {
        "rss:news.ltn.com.tw",
        "rss:tw.yahoo.com",
    }
    assert [s.source for s in resolve_feeds(settings(news_feed_disabled_hosts="yahoo.com"))] == [
        s.source for s in all_feeds if "yahoo" not in s.source
    ]
    assert not resolve_feeds(
        settings(news_feed_disabled_hosts="ltn.com.tw,feedburner.com,yahoo.com")
    )
    spec = FeedSpec("https://tw.stock.yahoo.com/rss", "rss:tw.yahoo.com", "tw.stock.yahoo.com")
    assert feed_disabled(spec, ["stock.yahoo.com"]) and not feed_disabled(spec, ["ahoo.com"])


def test_windows_and_open_close_blackouts() -> None:
    assert in_poll_window(taipei(7, 0), "07:00-22:00")
    assert not in_poll_window(taipei(6, 59), "07:00-22:00")
    assert not in_poll_window(taipei(22, 0), "07:00-22:00")
    for hour, minute in ((8, 55), (9, 0), (9, 9), (13, 20), (13, 39)):
        assert in_blackout(taipei(hour, minute)) and not in_poll_window(
            taipei(hour, minute), "07:00-22:00"
        )
    for hour, minute in ((8, 54), (9, 10), (13, 19), (13, 40)):
        assert not in_blackout(taipei(hour, minute))


def test_plan_polls_respects_interval_backoff_and_daily_budget() -> None:
    cfg = settings(news_feed_requests_per_day=3, news_feed_poll_minutes=30)
    specs = resolve_feeds(cfg)
    now = taipei(10, 0)
    assert len(plan_polls(specs, [], now, cfg)) == 3  # the budget caps a cold start
    spent = [
        FeedState(
            url=specs[0].url,
            source=specs[0].source,
            requests_day=now.astimezone(taipei(0).tzinfo).date(),
            requests_count=3,
        )
    ]
    assert plan_polls(specs, spent, now, cfg) == []
    recent = FeedState(
        url=specs[0].url,
        source=specs[0].source,
        last_attempt_at=now - timedelta(minutes=10),
    )
    due = plan_polls(specs, [recent], now, settings())
    assert specs[0] not in due and specs[1] in due
    blocked = FeedState(
        url=specs[1].url, source=specs[1].source, blocked_until=now + timedelta(hours=1)
    )
    assert specs[1] not in plan_polls(specs, [blocked], now, settings())
    expired = blocked.model_copy(update={"blocked_until": now - timedelta(minutes=1)})
    assert specs[1] in plan_polls(specs, [expired], now, settings())
    assert plan_polls(specs, [], taipei(9, 0), settings()) == []
    assert plan_polls(specs, [], now, settings(news_feed_enabled=False)) == []


def test_budget_rolls_over_at_the_taipei_day() -> None:
    spec = FeedSpec("https://x.test/f.xml", "rss:x.test", "x.test")
    late = datetime(2026, 11, 30, 15, 59, tzinfo=UTC)  # 23:59 Taipei
    state = after_attempt(
        None,
        spec,
        late,
        status="ok",
        http=200,
        items=3,
        etag=None,
        last_modified=None,
        backoff=timedelta(hours=6),
    )
    again = after_attempt(
        state,
        spec,
        late,
        status="ok",
        http=200,
        items=3,
        etag=None,
        last_modified=None,
        backoff=timedelta(hours=6),
    )
    assert again.requests_count == 2
    next_day = after_attempt(
        again,
        spec,
        late + timedelta(minutes=2),
        status="ok",
        http=200,
        items=3,
        etag=None,
        last_modified=None,
        backoff=timedelta(hours=6),
    )
    assert next_day.requests_count == 1


def test_a_blocked_attempt_sets_blocked_until_and_keeps_old_validators() -> None:
    spec = FeedSpec("https://x.test/f.xml", "rss:x.test", "x.test")
    now = taipei(10)
    good = after_attempt(
        None,
        spec,
        now,
        status="ok",
        http=200,
        items=3,
        etag='"a"',
        last_modified="m",
        backoff=timedelta(hours=6),
    )
    bad = after_attempt(
        good,
        spec,
        now + timedelta(hours=1),
        status="blocked",
        http=403,
        items=0,
        etag=None,
        last_modified=None,
        backoff=timedelta(hours=6),
    )
    assert bad.blocked_until == now + timedelta(hours=7)
    assert bad.etag == '"a"' and bad.last_ok_at == good.last_ok_at and bad.last_status == "blocked"
