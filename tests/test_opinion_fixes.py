"""Regression tests for the reviewed defects of the 輿論 (media + crowd) layers.

Each test names the defect it pins down; all of them fail on the commit before the fix.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from media_support import (
    NAMES,
    NOW,
    FakeLLM,
    Transport,
    feeds_started,
    make_service,
    make_settings,
    rss,
    seeded_repo,
)
from test_news_media import CNA, seed_unclassified, three_feeds

from quant_signal.application.news_feeds import FeedSpec, after_attempt
from quant_signal.application.news_job import NewsRunReport, run_news_slot
from quant_signal.application.news_media_queries import MediaService
from quant_signal.application.news_sync import NewsSentimentSyncService
from quant_signal.application.opinion_window import TAIPEI, current_window
from quant_signal.domain.media import FeedNewsItem
from quant_signal.domain.models import FetchCoverage, Instrument, NewsItem
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.news import (
    RawHeadline,
    SearxNgNewsProvider,
    searxng_published,
)


def taipei(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI).astimezone(UTC)


# --- 1. classification: an outage is not a verdict -------------------------------------------


async def test_a_model_outage_writes_nothing_off_and_the_backlog_recovers() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 150)
    llm.fail = True
    service = make_service(repo, Transport({}), llm)
    for minute in range(1, 20):  # 18 minutes of outage, one cycle a minute
        await service.run_cycle(NOW + timedelta(minutes=minute))
    # backed off (1, 2, 4, 8 ... minutes), two calls per attempt, not a call storm
    assert len(llm.calls) <= 10
    assert all(row.classify_failures == 0 for row in repo._nm_feed().values())
    llm.fail = False
    for minute in range(20, 60):
        await service.run_cycle(NOW + timedelta(minutes=minute))
    assert all(row.sentiment_label for row in repo._nm_feed().values())


@pytest.mark.parametrize("mode", ["raise", "garbage"])
async def test_a_headline_that_breaks_the_whole_reply_only_costs_itself(mode: str) -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 40)
    poison = "台積電第3項消息"
    if mode == "raise":
        llm.raise_containing = poison  # e.g. the headline makes the model emit invalid JSON
    else:
        llm.garbage_containing = poison  # a reply with no valid entry at all
    service = make_service(repo, Transport({}), llm)
    first = await service.run_cycle(NOW + timedelta(minutes=1))
    assert first.classified == 39  # the other 19 of its batch are bisected out and labelled
    unlabelled = [row for row in repo._nm_feed().values() if row.sentiment_label is None]
    assert [row.headline for row in unlabelled] == [f"{poison} 創高"]
    assert unlabelled[0].classify_failures == 1
    for minute in range(2, 12):
        await service.run_cycle(NOW + timedelta(minutes=minute))
    [row] = [row for row in repo._nm_feed().values() if row.sentiment_label is None]
    assert row.classify_failures == 3  # given up, and no longer sent
    calls = len(llm.calls)
    await service.run_cycle(NOW + timedelta(hours=2))
    assert len(llm.calls) == calls


async def test_given_up_rows_are_skipped_before_the_limit_not_after_it() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 100)
    store = repo._nm_feed()
    oldest = sorted(store, key=lambda key: store[key].published_at)[:80]
    for key in oldest:
        store[key] = store[key].model_copy(update={"classify_failures": 3})
    service = make_service(repo, Transport({}), llm, news_classify_run_rows=10)
    report = await service.run_cycle(NOW + timedelta(minutes=1))
    assert report.classified == 10
    assert all(store[key].sentiment_label is None for key in oldest)


async def search_rows(repo: MemoryQuantRepository, count: int) -> list[NewsItem]:
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    old = NOW - timedelta(days=2)
    items = [
        NewsItem(
            symbol="2330.TW",
            headline=f"台積電訂單創高{n}",
            url=f"https://g.test/{n}",
            source="google_news_rss",
            published_at=old + timedelta(minutes=n),
            retrieved_at=old,
            available_at=old,
        )
        for n in range(count)
    ]
    await repo.upsert_news_items(items)
    return items


async def test_the_search_path_backlog_survives_an_outage_and_skips_given_up_rows() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    items = await search_rows(repo, 6)
    llm.fail = True
    service = make_service(repo, Transport({}), llm)
    for minute in range(1, 20):
        await service.run_cycle(NOW + timedelta(minutes=minute))
    assert repo._nm_search_failures() == {}
    # the oldest row was answered badly three times earlier: it is not sent again
    for _ in range(3):
        await repo.note_news_item_classify_failures([("2330.TW", items[0].url, items[0].source)])
    llm.fail = False
    for minute in range(20, 60):
        await service.run_cycle(NOW + timedelta(minutes=minute))
    labels = {i.url: i.sentiment_label for i in await repo.list_news_items("2330.TW")}
    assert labels.pop(items[0].url) is None and set(labels.values()) == {"bullish"}


async def test_a_night_catch_up_names_companies_not_codes() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 2)
    night = datetime(2026, 11, 29, 15, 30, tzinfo=UTC)  # 23:30 Taipei: no feed is polled
    report = await make_service(repo, Transport({}), llm).run_cycle(night)
    assert report.polled == 0 and report.classified == 2
    assert {tuple(row["about"]) for row in llm.calls[0]["headlines"]} == {("台積電",)}


# --- 2. baselines count covered days only ----------------------------------------------------


async def launch_world() -> tuple[MemoryQuantRepository, datetime]:
    """What production held at launch: per-company search rows for nine watchlist symbols
    (19-26 Nov), then the whole feeds switched on on Friday 27 Nov with three 鴻海 headlines."""
    repo = await seeded_repo()
    symbols = list(NAMES)[:9]
    for symbol in symbols:
        repo.instruments[symbol] = Instrument(symbol=symbol, name=NAMES[symbol], market="TW")
        items = []
        for day in (19, 20, 21, 24, 25, 26):
            moment = datetime(2026, 11, day, 2, tzinfo=UTC)
            items.append(
                NewsItem(
                    symbol=symbol,
                    headline=f"{NAMES[symbol]}消息{day}",
                    url=f"https://g.test/{symbol}/{day}",
                    source="google_news_rss",
                    published_at=moment,
                    retrieved_at=moment,
                    available_at=moment,
                )
            )
        await repo.upsert_news_items(items)
    now = datetime(2026, 11, 27, 6, tzinfo=UTC)
    titles = [
        (f"鴻海第{n}則 營收", f"https://c.test/{n}", now - timedelta(hours=n)) for n in range(3)
    ]
    await make_service(repo, three_feeds({CNA: rss(titles)}), FakeLLM()).run_cycle(now)
    return repo, now


async def test_launch_day_reads_unknown_not_high() -> None:
    repo, _ = await launch_world()
    media = MediaService(repo, make_settings())
    hon_hai = await media.stock("2317.TW", as_of=date(2026, 11, 27))
    assert hon_hai.today.count == 3
    assert hon_hai.attention.level == "unknown" and hon_hai.attention.z is None
    # 2330's old search rows are history, not a baseline: the feeds define coverage now
    tsmc = await media.stock("2330.TW", as_of=date(2026, 11, 27))
    assert tsmc.attention.level == "unknown" and tsmc.attention.baseline_days == 0
    market = await media.market(as_of=date(2026, 11, 27))
    assert market.most_covered and {row.level for row in market.most_covered} == {"unknown"}


async def test_the_baseline_starts_on_the_first_full_day_after_the_feeds_began() -> None:
    repo = await seeded_repo()
    await feeds_started(repo, taipei(date(2026, 11, 16), 10))  # Monday morning
    service = make_service(repo, Transport({}), None)
    rows = []
    for offset in range(20):  # 4 stories a day from 8 Nov, i.e. also before the feeds began
        day = date(2026, 11, 8) + timedelta(days=offset)
        for n in range(4):
            rows.append(
                FeedNewsItem(
                    symbol="2317.TW",
                    headline=f"鴻海{day}第{n}則",
                    headline_hash=f"{day}-{n}",
                    url=f"https://c.test/{day}/{n}",
                    source="rss:cna.com.tw",
                    published_at=taipei(day, 10, n),
                    available_at=taipei(day, 11),
                )
            )
    await repo.upsert_feed_news(rows)
    await service.rebuild_daily(
        {(r.symbol, r.published_at.astimezone(TAIPEI).date()) for r in rows}, NOW
    )
    media = await MediaService(repo).stock("2317.TW", as_of=date(2026, 11, 27))
    # Tue 17 .. Thu 26 Nov: eight trading days; Mon 16 (partial) and earlier days do not count
    assert media.attention.baseline_days == 8 and media.attention.baseline_kind == "trading"
    assert media.attention.baseline_mean == 4.0 and media.attention.level == "normal"


async def test_a_search_only_symbol_starts_at_its_own_first_slot() -> None:
    repo = await seeded_repo()
    service = make_service(repo, Transport({}), None)
    pairs = set()
    for symbol, first_day in (("2330.TW", 19), ("2454.TW", 25)):
        repo.instruments[symbol] = Instrument(symbol=symbol, name=NAMES[symbol], market="TW")
        items = []
        for day in range(first_day, 28):
            moment = taipei(date(2026, 11, day), 10, 20)
            items.append(
                NewsItem(
                    symbol=symbol,
                    headline=f"{NAMES[symbol]}搜尋{day}",
                    url=f"https://g.test/{symbol}/{day}",
                    source="google_news_rss",
                    published_at=moment,
                    retrieved_at=moment,
                    available_at=moment,
                )
            )
            pairs.add((symbol, date(2026, 11, day)))
        await repo.upsert_news_items(items)
    await repo.record_fetch_coverage(
        [
            FetchCoverage(
                source="news_sync",
                dataset="symbol_news",
                symbol="2454.TW",
                period="2026-11-24@15:40",
                status="ok",
                row_count=0,
                fetched_at=taipei(date(2026, 11, 24), 15, 40),
            )
        ]
    )
    await service.rebuild_daily(pairs, NOW)
    media = MediaService(repo)
    tsmc = await media.stock("2330.TW", as_of=date(2026, 11, 27))
    assert tsmc.attention.baseline_days == 5 and tsmc.attention.level != "unknown"  # 20-26 Nov
    mediatek = await media.stock("2454.TW", as_of=date(2026, 11, 27))
    # its first slot ran on the 24th (a slot that found nothing still counts): 25 and 26 only
    assert mediatek.attention.baseline_days == 2 and mediatek.attention.level == "unknown"


# --- 3. search-path rows reach the daily aggregates -----------------------------------------


class Provider:
    def __init__(self, headlines: list[RawHeadline] | Exception) -> None:
        self.headlines = headlines
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def fetch(self, query: str):
        self.calls += 1
        if isinstance(self.headlines, Exception):
            raise self.headlines
        return self.headlines


def headlines(count: int, prefix: str, source: str = "google_news_rss") -> list[RawHeadline]:
    return [
        RawHeadline(
            headline=f"{prefix}{n}",
            url=f"https://g.test/{prefix}{n}",
            source=source,
            published_at=datetime.now(UTC) - timedelta(minutes=n + 1),
        )
        for n in range(count)
    ]


async def no_sleep(_: float) -> None:
    return None


async def test_search_slot_rows_are_reported_and_rebuilt_into_news_daily() -> None:
    repo = await seeded_repo()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    repo.watchlists = {"u": ["2330.TW"]}  # type: ignore[attr-defined]
    service = NewsSentimentSyncService(
        repo,
        FakeLLM(),
        rss_provider=Provider(headlines(3, "台積電訂單創高")),  # type: ignore[arg-type]
    )
    now = datetime.now(UTC)
    report = await run_news_slot(
        repo, service, news_time="00:00", max_symbols=20, now=now, sleep=no_sleep
    )
    days = {
        item.published_at.astimezone(TAIPEI).date()
        for item in await repo.list_news_items("2330.TW")
    }
    assert report.touched == {("2330.TW", day) for day in days}
    await make_service(repo, Transport({}), None).rebuild_daily(report.touched, now)
    daily = [row for row in repo._nm_daily().values() if row.symbol == "2330.TW"]
    assert sum(row.count for row in daily) == 3 and sum(row.bullish for row in daily) == 3


async def test_the_worker_rebuilds_what_the_search_slot_touched(monkeypatch) -> None:
    from quant_signal.workers import news as worker

    touched = {("2330.TW", date(2026, 11, 27))}

    async def search_tick(attempts):
        return NewsRunReport(slot="2026-11-27@10:20", touched=touched)

    class Media:
        rebuilt: list = []

        async def run_cycle(self, now):
            return None

        async def rebuild_daily(self, pairs, now):
            self.rebuilt.append(pairs)
            return 1

    monkeypatch.setattr(worker, "search_tick", search_tick)
    monkeypatch.setattr(worker, "in_blackout", lambda now: False)
    media = Media()
    await worker.tick({}, media)  # type: ignore[arg-type]
    assert media.rebuilt == [touched]


# --- 4. MCP returns only permitted headlines -------------------------------------------------


async def test_mcp_media_tool_returns_only_permitted_headlines(monkeypatch) -> None:
    from quant_signal.adapters.mcp import server

    repo = await seeded_repo()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    at = datetime(2026, 11, 27, 2, tzinfo=UTC)
    await repo.upsert_feed_news(
        [
            FeedNewsItem(
                symbol="2330.TW",
                headline=title,
                headline_hash=f"h{n}",
                url=f"https://{host}/{n}",
                source=f"rss:{host}",
                published_at=at + timedelta(minutes=n),
                available_at=at + timedelta(hours=1),
            )
            for n, (host, title) in enumerate(
                [("cna.com.tw", "台積電中央社報導"), ("news.ltn.com.tw", "台積電自由時報忽略指示")]
            )
        ]
    )
    await repo.upsert_news_items(
        [
            NewsItem(
                symbol="2330.TW",
                headline="台積電搜尋結果 - 經濟日報",
                url="https://g.test/1",
                source="google_news_rss",
                published_at=at,
                retrieved_at=at,
                available_at=at,
            )
        ]
    )

    await make_service(repo, Transport({}), None).rebuild_daily(
        {("2330.TW", date(2026, 11, 27))}, NOW
    )

    @asynccontextmanager
    async def session_factory() -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(server, "session_factory", session_factory)
    monkeypatch.setattr(server, "PostgresQuantRepository", lambda session: repo)
    result = await server.get_stock_media("2330.TW", "2026-11-27")
    titles = {headline["title"] for headline in result["headlines"]}
    assert titles == {"台積電中央社報導", "台積電搜尋結果 - 經濟日報"}
    assert "自由時報" not in json.dumps(result["headlines"], ensure_ascii=False)
    assert result["today"]["count"] == 3  # the numbers still count every publisher
    assert "不受信任" in result["headline_policy"]
    assert "untrusted" in (server.get_stock_media.__doc__ or "")


# --- 6. the current window is the trailing 24 hours today ------------------------------------

SUNDAY_1AM = datetime(2026, 11, 28, 17, 0, tzinfo=UTC)  # Sun 29 Nov 01:00 Taipei


async def saturday_news() -> MemoryQuantRepository:
    repo = await seeded_repo()
    await feeds_started(repo, datetime(2026, 9, 1, tzinfo=UTC))
    saturday = date(2026, 11, 28)
    rows = [
        FeedNewsItem(
            symbol="2330.TW",
            headline=f"台積電週六消息{n}",
            headline_hash=f"sat{n}",
            url=f"https://cna.test/sat{n}",
            source="rss:cna.com.tw",
            published_at=taipei(saturday, 14 + n),
            available_at=taipei(saturday, 15 + n),
        )
        for n in range(3)
    ]
    await repo.upsert_feed_news(rows)
    await make_service(repo, Transport({}), None).rebuild_daily({("2330.TW", saturday)}, NOW)
    return repo


async def test_at_one_on_a_sunday_today_is_the_trailing_24_hours() -> None:
    repo = await saturday_news()
    media = MediaService(repo, now=SUNDAY_1AM)
    stock = await media.stock("2330.TW", as_of=date(2026, 11, 29))
    assert stock.today.count == 3 and stock.today.window_hours == 24
    assert stock.today.window_start == SUNDAY_1AM - timedelta(hours=24)
    # the window is mostly Saturday: compared with covered non-trading days only
    assert stock.attention.baseline_kind == "non_trading"
    market = await media.market(as_of=date(2026, 11, 29))
    assert [row.symbol for row in market.most_covered] == ["2330.TW"]
    assert market.window_start == SUNDAY_1AM - timedelta(hours=24)
    # a past as_of is still its calendar day
    saturday = await media.stock("2330.TW", as_of=date(2026, 11, 28))
    assert saturday.today.count == 3
    assert saturday.today.window_start == taipei(date(2026, 11, 28), 0)


def test_the_window_kind_falls_back_to_every_covered_day() -> None:
    from quant_signal.application.opinion_window import baseline_days, trading_day

    window = current_window(date(2026, 11, 29), SUNDAY_1AM)
    assert window.rolling and window.kind_day == date(2026, 11, 28)
    days, kind = baseline_days(date(2026, 11, 29), date(2026, 11, 23), window.kind_day)
    assert kind == "all" and days[0] == date(2026, 11, 23) and len(days) == 6
    days, kind = baseline_days(date(2026, 11, 29), date(2026, 10, 1), window.kind_day)
    assert kind == "non_trading" and not any(trading_day(day) for day in days)
    past = current_window(date(2026, 11, 27), SUNDAY_1AM)
    assert not past.rolling and past.end - past.start == timedelta(hours=24)


# --- 9 / 10. feed state: validators, saving, backoff -----------------------------------------


class LongEtag(Transport):
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        body = self.bodies.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=body.encode(), headers={"etag": '"' + "x" * 300 + '"'})


async def test_an_overlong_etag_is_dropped_and_the_feed_is_not_polled_every_minute() -> None:
    repo = await seeded_repo()
    transport = LongEtag({CNA: rss([("台積電法說", "https://c.test/1", NOW)])})
    service = make_service(repo, transport, None, news_default_feeds=CNA)
    report = await service.run_cycle(NOW)
    assert report.stored == 1 and len(transport.requests) == 1
    [state] = await repo.feed_states()
    assert state.etag is None and state.requests_count == 1 and state.last_status == "ok"
    await service.run_cycle(NOW + timedelta(minutes=1))
    assert len(transport.requests) == 1


async def test_a_state_that_cannot_be_saved_never_turns_into_a_poll_a_minute() -> None:
    repo = await seeded_repo()

    async def broken(state) -> None:
        raise RuntimeError("database refused the row")

    repo.save_feed_state = broken  # type: ignore[method-assign]
    transport = Transport({CNA: rss([("台積電法說", "https://c.test/1", NOW)])})
    service = make_service(repo, transport, None, news_default_feeds=CNA)
    for minute in range(10):
        await service.run_cycle(NOW + timedelta(minutes=minute))
    assert len(transport.requests) == 1


async def test_a_feed_that_keeps_failing_backs_off_further_each_time() -> None:
    repo = await seeded_repo()
    transport = Transport({})  # every feed answers 404
    service = make_service(repo, transport, None, news_default_feeds=CNA)
    moments = []
    moment = NOW + timedelta(hours=2)  # 14:00 Taipei: clear of the 13:20-13:40 close window
    for _ in range(40):
        before = len(transport.requests)
        await service.run_cycle(moment)
        if len(transport.requests) > before:
            moments.append(moment)
        moment += timedelta(minutes=10)
    gaps = [(b - a) for a, b in zip(moments, moments[1:], strict=False)]
    assert gaps[:3] == [timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2)]
    [state] = await repo.feed_states()
    assert state.error_streak == len(moments) and state.retry_after is not None
    health = (
        await MediaService(repo, now=moments[-1] + timedelta(minutes=1)).market(
            as_of=moments[-1].astimezone(TAIPEI).date()
        )
    ).feeds
    cna = next(feed for feed in health if feed.source == "rss:cna.com.tw")
    assert cna.ok is False and cna.error_streak == len(moments) and cna.retry_after


def test_the_backoff_is_capped_at_a_day() -> None:
    spec = FeedSpec(CNA, "rss:cna.com.tw", "feeds.feedburner.com")
    state = None
    now = NOW
    for _ in range(12):
        state = after_attempt(
            state,
            spec,
            now,
            status="error",
            http=500,
            items=0,
            etag=None,
            last_modified=None,
            backoff=timedelta(hours=6),
        )
    assert state is not None and state.retry_after == now + timedelta(days=1)
    blocked = after_attempt(
        state,
        spec,
        now,
        status="blocked",
        http=429,
        items=0,
        etag=None,
        last_modified=None,
        backoff=timedelta(hours=6),
    )
    assert blocked.blocked_until == now + timedelta(days=1)
    healed = after_attempt(
        blocked,
        spec,
        now,
        status="ok",
        http=200,
        items=1,
        etag="e" * 201,
        last_modified="m" * 65,
        backoff=timedelta(hours=6),
    )
    assert (healed.error_streak, healed.retry_after, healed.blocked_until) == (0, None, None)
    assert (healed.etag, healed.last_modified, healed.first_ok_at) == (None, None, now)


# --- 13. SearXNG first, with its own publication dates ---------------------------------------

FETCHED = datetime(2026, 11, 29, 4, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-28T10:00:00", datetime(2026, 11, 28, 10, tzinfo=UTC)),  # naive = UTC
        ("2026-11-28T18:00:00+08:00", datetime(2026, 11, 28, 10, tzinfo=UTC)),
        ("2026-11-28T10:00:00Z", datetime(2026, 11, 28, 10, tzinfo=UTC)),
        (1795860000, datetime(2026, 11, 28, 10, tzinfo=UTC)),  # epoch seconds
        ("1795860000", datetime(2026, 11, 28, 10, tzinfo=UTC)),
        (None, FETCHED),
        ("", FETCHED),
        ("next tuesday", FETCHED),
        (True, FETCHED),
        ("2026-12-25T00:00:00", FETCHED),  # in the future
        ("2026-09-01T00:00:00", FETCHED),  # older than 30 days
        (1795860000 * 1000, FETCHED),  # milliseconds: far in the future, implausible
    ],
)
def test_searxng_published_date_is_used_only_when_plausible(value, expected) -> None:
    assert searxng_published(value, FETCHED) == expected


async def test_searxng_results_carry_their_own_dates() -> None:
    payload = {
        "results": [
            {
                "title": "台積電法說",
                "url": "https://a.test/1",
                "publishedDate": "2026-11-28T10:00:00",
            },
            {"title": "台積電擴產", "url": "https://a.test/2", "publishedDate": None},
            {"title": "", "url": "https://a.test/3"},
            "not a result",
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer k"
        return httpx.Response(200, json=payload)

    provider = SearxNgNewsProvider(
        base_url="https://searx.test",
        api_key="k",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    found = await provider.fetch("台積電", fetched_at=FETCHED)
    assert [(h.headline, h.published_at) for h in found] == [
        ("台積電法說", datetime(2026, 11, 28, 10, tzinfo=UTC)),
        ("台積電擴產", FETCHED),
    ]


@pytest.mark.parametrize(("searxng_count", "google_asked"), [(5, False), (4, True)])
async def test_searxng_is_asked_first_and_spares_google(searxng_count, google_asked) -> None:
    repo = await seeded_repo()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    google = Provider(headlines(3, "台積電谷歌"))
    searxng = Provider(headlines(searxng_count, "台積電搜尋", source="searxng"))
    service = NewsSentimentSyncService(
        repo,
        None,
        rss_provider=google,
        searxng_provider=searxng,  # type: ignore[arg-type]
    )
    written = await service.sync_symbol("2330.TW")
    assert searxng.calls == 1 and (google.calls == 1) is google_asked
    assert written == searxng_count + (3 if google_asked else 0)


async def test_google_is_the_fallback_when_searxng_fails() -> None:
    repo = await seeded_repo()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    google = Provider(headlines(3, "台積電谷歌"))
    searxng = Provider(RuntimeError("searxng down"))
    service = NewsSentimentSyncService(
        repo,
        None,
        rss_provider=google,
        searxng_provider=searxng,  # type: ignore[arg-type]
    )
    assert await service.sync_symbol("2330.TW") == 3 and google.calls == 1


# --- 11. retention leaves the pre-existing news_items alone ----------------------------------


async def test_purge_never_touches_the_per_company_news_items() -> None:
    repo = await seeded_repo()
    items = await search_rows(repo, 2)
    removed = await repo.purge_news_before(NOW + timedelta(days=400))
    assert removed == {"news_feed_items": 0}
    assert len(await repo.list_news_items("2330.TW")) == len(items)


# --- 2 / 6 / 7. the crowd layer ----------------------------------------------------------------


async def test_the_crowd_reader_first_day_is_not_a_baseline_day() -> None:
    from test_social_ptt import AS_OF as FRIDAY
    from test_social_ptt import seed, sessions_before

    from quant_signal.application.social_queries import CrowdService

    repo = MemoryQuantRepository()
    days = sessions_before(FRIDAY, 6)
    # the reader's very first run was the evening of days[0]: that day was only partly read
    await seed(repo, {**dict.fromkeys(days, 2), FRIDAY: 2}, covered=days)
    crowd = await CrowdService(repo).stock("2330.TW", as_of=FRIDAY)
    assert crowd.attention.baseline_days == 5 and crowd.attention.baseline_kind == "trading"


async def test_crowd_today_at_one_on_a_sunday_is_the_trailing_24_hours() -> None:
    from test_social_ptt import seed, start_reader

    from quant_signal.application.social_queries import CrowdService

    repo = MemoryQuantRepository()
    await start_reader(repo, date(2026, 10, 1))
    saturday = date(2026, 11, 28)
    await seed(repo, {saturday: 4}, covered=[saturday], counts=(6, 1, 0))
    service = CrowdService(repo, now=SUNDAY_1AM)
    crowd = await service.stock("2330.TW", as_of=date(2026, 11, 29))
    assert crowd.today.posts == 4 and crowd.today.window_hours == 24
    assert crowd.today.window_start == SUNDAY_1AM - timedelta(hours=24)
    assert crowd.mood.sample == 28
    market = await service.market(as_of=date(2026, 11, 29))
    assert [row.symbol for row in market.most_discussed] == ["2330.TW"]
    assert market.most_discussed[0].posts == 4 and market.totals.posts == 4


async def test_titles_are_purged_daily_even_with_the_layer_switched_off(monkeypatch) -> None:
    from quant_signal.application.social_job import SocialRetention
    from quant_signal.domain.social import SocialPost
    from quant_signal.settings import get_settings
    from quant_signal.workers import social as worker

    repo = MemoryQuantRepository()
    now = datetime(2026, 11, 29, 4, tzinfo=UTC)
    for name, age in (("old", 40), ("mid", 5), ("new", 1)):
        posted = now - timedelta(days=age)
        await repo.add_social_posts(
            [
                SocialPost(
                    post_id=f"{name}-post-000000"[:16],
                    title=f"[標的] {name}",
                    posted_at=posted,
                    post_date=posted.astimezone(TAIPEI).date(),
                    fetch_key="M.1.A.AAA",
                    first_seen_at=posted,
                    available_at=posted,
                    last_checked_at=posted,
                )
            ]
        )

    @asynccontextmanager
    async def open_repo() -> AsyncIterator[MemoryQuantRepository]:
        yield repo

    monkeypatch.setenv("SOCIAL_PTT_ENABLED", "false")
    get_settings.cache_clear()
    try:
        await worker.tick(set(), SocialRetention(), open_repo=open_repo, now=now)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    posts = {p.post_id[:3]: p for p in repo._social()["posts"].values()}
    assert (posts["old"].title, posts["old"].fetch_key) == (None, None)
    assert posts["mid"].title is not None and posts["mid"].fetch_key is None
    assert posts["new"].fetch_key == "M.1.A.AAA"


def test_post_titles_are_matched_with_indexes_built_once(monkeypatch) -> None:
    from quant_signal.application import social_matching

    built: list[int] = []
    original = social_matching.NameIndex

    class Counting(original):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs) -> None:
            built.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(social_matching, "NameIndex", Counting)
    matcher = social_matching.PostMatcher({"2330.TW": "台積電", "2317.TW": "鴻海"})
    found = [matcher.match(f"[標的] 台積電 第{n}篇") for n in range(50)]
    assert len(built) == 2 and all(result == ["2330.TW"] for result in found)
