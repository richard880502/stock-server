"""Media layer service: ingest, dedupe, classification catch-up, aggregates, as-of reads."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from media_support import NOW, FakeLLM, Transport, make_service, rss, seeded_repo

from quant_signal.application.news_matching import headline_hash
from quant_signal.application.news_media import (
    FEED_CLASSIFICATION_PROMPT,
    aggregate_day,
)
from quant_signal.application.news_media_queries import MediaService
from quant_signal.domain.media import MAX_SYMBOLS_PER_HEADLINE, FeedNewsItem, MediaRawRow
from quant_signal.domain.models import Instrument, NewsItem

CNA = "https://feeds.feedburner.com/rsscna/finance"
LTN = "https://news.ltn.com.tw/rss/business.xml"
YAHOO = "https://tw.stock.yahoo.com/rss?category=tw-market"
ALL_URLS = [CNA, LTN, YAHOO]


def three_feeds(bodies: dict[str, str]) -> Transport:
    return Transport({url: bodies.get(url, rss([])) for url in ALL_URLS})


def story(title: str, n: int, hours_ago: float = 2.0) -> tuple[str, str, datetime]:
    return (title, f"https://x.test/{n}", NOW - timedelta(hours=hours_ago))


# --- ingest from the real feed fixtures ---------------------------------------------------------


async def test_cycle_matches_stores_dedupes_and_drops_market_wide_headlines() -> None:
    repo, transport, llm = await seeded_repo(), Transport(), FakeLLM()
    service = make_service(repo, transport, llm)
    report = await service.run_cycle(NOW)

    assert report.polled == 5 and report.ok == 5 and report.errors == 0
    assert report.parsed == 23 and report.unmatched == 13  # market-wide headlines are dropped
    stored = list(repo._nm_feed().values())
    assert report.stored == len(stored) == 9
    # one headline naming two companies is filed under both; the same url from the two Yahoo
    # feeds is one row
    both = [r for r in stored if r.headline.startswith("瑞銀稱美國出口管制")]
    assert {r.symbol for r in both} == {"2330.TW", "2317.TW"}
    assert len({(r.symbol, r.url, r.source) for r in stored}) == len(stored)
    assert all(len(r.headline) <= 120 and r.url.startswith("https://") for r in stored)
    assert {r.source for r in stored} == {"rss:news.ltn.com.tw", "rss:tw.yahoo.com"}
    # classification: 8 distinct headlines, one LLM call, the untrusted-text rule is in the prompt
    assert len(llm.calls) == 1 and llm.headlines_sent == 8 and report.classified == 8
    assert "不受信任" in llm.prompts[0] and llm.prompts[0] == FEED_CLASSIFICATION_PROMPT
    assert all(r.sentiment_label for r in repo._nm_feed().values())


async def test_second_poll_is_conditional_and_stores_nothing_new() -> None:
    repo, transport, llm = await seeded_repo(), Transport(), FakeLLM()
    service = make_service(repo, transport, llm)
    await service.run_cycle(NOW)
    before = (len(repo._nm_feed()), len(llm.calls), len(repo._nm_daily()))
    quiet = await service.run_cycle(NOW + timedelta(minutes=10))  # not due yet
    assert quiet.polled == 0
    again = await service.run_cycle(NOW + timedelta(minutes=31))
    assert again.polled == 5 and again.not_modified == 5 and again.stored == 0
    assert (len(repo._nm_feed()), len(llm.calls), len(repo._nm_daily())) == before
    states = {s.url: s for s in await repo.feed_states()}
    assert all(s.last_status == "not_modified" and s.requests_count == 2 for s in states.values())


async def test_the_same_story_from_two_publishers_is_one_headline_and_two_sources() -> None:
    title = "台積電法說會釋出樂觀展望 營收創高"
    transport = three_feeds(
        {
            CNA: rss([(title, "https://cna.test/1", NOW - timedelta(hours=3))]),
            LTN: rss([(f"{title} - 自由時報", "https://ltn.test/1", NOW - timedelta(hours=2))]),
        }
    )
    repo, llm = await seeded_repo(), FakeLLM()
    await make_service(repo, transport, llm).run_cycle(NOW)

    rows = list(repo._nm_feed().values())
    assert len(rows) == 2 and len({r.headline_hash for r in rows}) == 1
    assert llm.headlines_sent == 1  # one classification for the story, not one per publisher
    assert {r.sentiment_label for r in rows} == {"bullish"}
    [daily] = repo._nm_daily().values()
    assert (daily.count, daily.sources, daily.bullish) == (1, 2, 1)
    assert daily.source_keys == "rss:cna.com.tw,rss:news.ltn.com.tw"


async def test_a_headline_already_classified_is_not_classified_again_for_a_new_symbol() -> None:
    first = "台積電 創高 帶動鴻海"
    transport = three_feeds({CNA: rss([(first, "https://cna.test/1", NOW - timedelta(hours=3))])})
    repo, llm = await seeded_repo(), FakeLLM()
    service = make_service(repo, transport, llm)
    await service.run_cycle(NOW)
    assert llm.headlines_sent == 1
    # a second publisher carries the same story an hour later: label is reused
    transport.bodies[LTN] = rss([(first, "https://ltn.test/9", NOW - timedelta(hours=1))])
    await service.run_cycle(NOW + timedelta(minutes=40))
    assert llm.headlines_sent == 1
    assert {(r.source, r.sentiment_label) for r in repo._nm_feed().values()} == {
        ("rss:cna.com.tw", "bullish"),
        ("rss:news.ltn.com.tw", "bullish"),
    }


async def test_a_headline_naming_many_companies_keeps_the_first_five() -> None:
    title = "鴻海、台積電、聯發科、廣達、台達電、中華電、國泰金齊漲"
    transport = three_feeds({CNA: rss([(title, "https://cna.test/1", NOW - timedelta(hours=1))])})
    repo = await seeded_repo()
    await make_service(repo, transport, None).run_cycle(NOW)
    symbols = [r.symbol for r in repo._nm_feed().values()]
    assert MAX_SYMBOLS_PER_HEADLINE == 5 and len(symbols) == 5
    assert set(symbols) == {"2317.TW", "2330.TW", "2454.TW", "2382.TW", "2308.TW"}


async def test_old_stories_and_non_http_links_are_not_ingested() -> None:
    transport = three_feeds(
        {
            CNA: rss(
                [
                    ("台積電舊聞", "https://cna.test/old", NOW - timedelta(days=40)),
                    ("台積電新聞", "ftp://cna.test/ftp", NOW - timedelta(hours=1)),
                    ("台積電今天的新聞", "https://cna.test/new", NOW - timedelta(hours=1)),
                ]
            )
        }
    )
    repo = await seeded_repo()
    await make_service(repo, transport, None).run_cycle(NOW)
    assert [r.headline for r in repo._nm_feed().values()] == ["台積電今天的新聞"]


async def test_without_an_llm_rows_are_stored_unclassified_and_counted_as_such() -> None:
    repo, transport = await seeded_repo(), Transport()
    report = await make_service(repo, transport, None).run_cycle(NOW)
    assert report.stored == 9 and report.classified == 0
    assert all(r.sentiment_label is None for r in repo._nm_feed().values())
    assert sum(d.unclassified for d in repo._nm_daily().values()) == 9  # one per (symbol, story)


# --- scheduler behaviour on refusals, budget and kill switch ------------------------------------


async def test_a_refusing_feed_is_left_alone_for_hours_and_never_retried_in_a_loop() -> None:
    repo, transport = await seeded_repo(), Transport()
    transport.status[LTN] = 403
    service = make_service(repo, transport, None)
    report = await service.run_cycle(NOW)
    assert report.blocked == 1 and report.ok == 4
    assert transport.requests.count(LTN) == 1
    for minutes in (31, 62, 200, 340):
        await service.run_cycle(NOW + timedelta(minutes=minutes))
    assert transport.requests.count(LTN) == 1  # still inside the 6 h back-off
    state = next(s for s in await repo.feed_states() if s.url == LTN)
    assert state.last_status == "blocked" and state.blocked_until == NOW + timedelta(hours=6)
    transport.status.pop(LTN)
    await service.run_cycle(NOW + timedelta(hours=6, minutes=5))
    assert transport.requests.count(LTN) == 2


async def test_429_is_also_a_block_and_other_errors_are_just_retried_next_interval() -> None:
    repo, transport = await seeded_repo(), Transport()
    transport.status[CNA] = 429
    transport.status[YAHOO] = 500
    service = make_service(repo, transport, None)
    report = await service.run_cycle(NOW)
    assert report.blocked == 1 and report.errors == 1
    await service.run_cycle(NOW + timedelta(minutes=31))
    assert transport.requests.count(CNA) == 1 and transport.requests.count(YAHOO) == 2


async def test_the_daily_request_budget_is_a_hard_cap() -> None:
    repo, transport = await seeded_repo(), Transport()
    service = make_service(repo, transport, None, news_feed_requests_per_day=7)
    for step in range(6):
        await service.run_cycle(NOW + timedelta(minutes=31 * step))
    assert len(transport.requests) == 7
    next_day = NOW + timedelta(days=1)
    await service.run_cycle(next_day)
    assert len(transport.requests) == 12


async def test_kill_switch_stops_requests_to_a_host_without_a_code_change() -> None:
    repo, transport = await seeded_repo(), Transport()
    service = make_service(repo, transport, None, news_feed_disabled_hosts="yahoo.com")
    await service.run_cycle(NOW)
    assert len(transport.requests) == 3 and not any("yahoo" in u for u in transport.requests)


async def test_no_network_inside_the_open_window_or_outside_the_poll_hours() -> None:
    repo, transport = await seeded_repo(), Transport()
    service = make_service(repo, transport, None)
    opening = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)  # 09:00 Taipei
    night = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)  # 23:30 Taipei
    for moment in (opening, night):
        assert (await service.run_cycle(moment)).polled == 0
    assert transport.requests == []


# --- classification catch-up ------------------------------------------------------------------


async def seed_unclassified(repo, service_llm_off, count: int) -> None:
    titles = [
        (f"台積電第{n}項消息 創高", f"https://x.test/{n}", NOW - timedelta(hours=n))
        for n in range(count)
    ]
    transport = three_feeds({CNA: rss(titles)})
    await make_service(repo, transport, None).run_cycle(NOW)


async def test_catch_up_is_oldest_first_bounded_per_run_and_by_the_daily_budget() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 12)
    assert all(r.sentiment_label is None for r in repo._nm_feed().values())

    service = make_service(
        Repo := repo, Transport({}), llm, news_classify_run_rows=5, news_classify_daily_rows=8
    )
    first = await service.run_cycle(NOW + timedelta(minutes=1))
    assert first.classified == 5 and first.backlog_after == 7
    labelled = sorted(
        (r for r in Repo._nm_feed().values() if r.sentiment_label), key=lambda r: r.published_at
    )
    assert [r.headline for r in labelled] == [f"台積電第{n}項消息 創高" for n in (11, 10, 9, 8, 7)]
    second = await service.run_cycle(NOW + timedelta(minutes=2))
    assert second.classified == 3  # the daily budget of 8 rows runs out
    third = await service.run_cycle(NOW + timedelta(minutes=3))
    assert third.classified == 0 and "daily classification budget used up" in third.notes
    tomorrow = await service.run_cycle(NOW + timedelta(days=1, minutes=1))
    assert tomorrow.classified == 4  # the rest, on the next Taipei day


async def test_catch_up_is_idempotent_once_everything_is_labelled() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 4)
    service = make_service(repo, Transport({}), llm)
    assert (await service.run_cycle(NOW)).classified == 4
    calls = len(llm.calls)
    again = await service.run_cycle(NOW + timedelta(minutes=5))
    assert again.classified == 0 and len(llm.calls) == calls


async def test_a_failing_model_loses_no_rows_and_a_later_run_classifies_them() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 3)
    llm.fail = True
    service = make_service(repo, Transport({}), llm)
    failed = await service.run_cycle(NOW)
    assert failed.classified == 0 and len(repo._nm_feed()) == 3
    assert all(r.sentiment_label is None for r in repo._nm_feed().values())
    llm.fail = False
    healed = await service.run_cycle(NOW + timedelta(minutes=5))
    assert healed.classified == 3


async def test_a_headline_the_model_never_answers_is_given_up_after_three_tries() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await seed_unclassified(repo, None, 2)
    llm.skip_containing = "第0項"
    service = make_service(repo, Transport({}), llm)
    for step in range(6):
        await service.run_cycle(NOW + timedelta(minutes=step))
    sent_about_poison = sum(
        1 for call in llm.calls for row in call["headlines"] if "第0項" in row["headline"]
    )
    assert sent_about_poison == 3
    unlabelled = [r for r in repo._nm_feed().values() if r.sentiment_label is None]
    assert [r.headline for r in unlabelled] == ["台積電第0項消息 創高"]


async def test_the_search_path_backlog_is_classified_too() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    old = NOW - timedelta(days=2)
    await repo.upsert_news_items(
        [
            NewsItem(
                symbol="2330.TW",
                headline=f"台積電訂單創高{n}",
                url=f"https://g.test/{n}",
                source="google_news_rss",
                published_at=old + timedelta(minutes=n),
                retrieved_at=old,
                available_at=old,
            )
            for n in range(3)
        ]
    )
    report = await make_service(repo, Transport({}), llm).run_cycle(NOW)
    assert report.classified == 3
    items = await repo.list_news_items("2330.TW")
    assert {i.sentiment_label for i in items} == {"bullish"}
    assert llm.calls[0]["symbol"] == "2330.TW"  # the search path keeps its own prompt shape


# --- aggregates and point in time -------------------------------------------------------------


def raw(title: str, source: str, label, available: datetime, *, classified=None) -> MediaRawRow:
    return MediaRawRow(
        symbol="2330.TW",
        headline=title,
        headline_hash=headline_hash(title),
        url=f"https://{source}/{abs(hash(title + source))}",
        source=source,
        published_at=available,
        available_at=available,
        label=label,
        classified_at=classified,
    )


def test_aggregate_counts_stories_not_copies_and_stamps_the_newest_event() -> None:
    t0 = datetime(2026, 11, 27, 2, tzinfo=UTC)
    rows = [
        raw("台積電創高", "rss:a.test", None, t0),
        raw(
            "台積電創高 - 某報",
            "rss:b.test",
            "bullish",
            t0 + timedelta(hours=1),
            classified=t0 + timedelta(hours=3),
        ),
        raw("鴻海下滑", "rss:a.test", "bearish", t0, classified=t0 + timedelta(hours=2)),
        raw("別的消息", "google_news_rss", None, t0 + timedelta(hours=4)),
    ]
    daily = aggregate_day("2330.TW", date(2026, 11, 27), rows)
    assert daily is not None
    assert (daily.count, daily.bullish, daily.bearish, daily.unclassified) == (3, 1, 1, 1)
    assert daily.sources == 3 and daily.available_at == t0 + timedelta(hours=4)
    assert aggregate_day("2330.TW", date(2026, 11, 27), []) is None


async def test_late_fetch_creates_a_new_revision_and_never_changes_yesterdays_view() -> None:
    day = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)  # Fri 14:00 Taipei
    morning = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
    repo, llm = await seeded_repo(), FakeLLM()
    transport = three_feeds({CNA: rss([("台積電法說會創高", "https://cna.test/1", day)])})
    service = make_service(repo, transport, llm)
    await service.run_cycle(morning)
    # Saturday: a second story *published on Friday* is fetched only now
    transport.bodies[LTN] = rss(
        [("台積電營收下滑", "https://ltn.test/2", day + timedelta(hours=1))]
    )
    saturday = datetime(2026, 11, 28, 4, 0, tzinfo=UTC)
    await service.run_cycle(saturday)

    revisions = sorted(
        (r for r in repo._nm_daily().values() if r.symbol == "2330.TW"), key=lambda r: r.revision
    )
    assert [(r.revision, r.count) for r in revisions] == [(1, 1), (2, 2)]
    assert revisions[0].available_at < revisions[1].available_at
    media = MediaService(repo)
    friday = await media.stock("2330.TW", as_of=date(2026, 11, 27), days=7)
    assert friday.today.count == 1 and [h.title for h in friday.headlines] == ["台積電法說會創高"]
    later = await media.stock("2330.TW", as_of=date(2026, 11, 28), days=7)
    friday_point = next(p for p in later.history if p.date == date(2026, 11, 27))
    assert friday_point.count == 2  # known by Saturday, and only then
    assert friday.data_through == revisions[0].available_at
    # an unchanged re-run adds no revision
    await service.run_cycle(saturday + timedelta(minutes=40))
    assert len([r for r in repo._nm_daily().values() if r.symbol == "2330.TW"]) == 2


async def test_a_label_written_later_is_a_new_revision_visible_only_after_it() -> None:
    day = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)
    repo, llm = await seeded_repo(), FakeLLM()
    transport = three_feeds({CNA: rss([("台積電法說會創高", "https://cna.test/1", day)])})
    await make_service(repo, transport, None).run_cycle(datetime(2026, 11, 27, 8, tzinfo=UTC))
    await make_service(repo, Transport({}), llm).run_cycle(datetime(2026, 11, 29, 4, tzinfo=UTC))
    media = MediaService(repo, now=datetime(2026, 11, 29, 5, tzinfo=UTC))
    friday = await media.stock("2330.TW", as_of=date(2026, 11, 27), days=7)
    assert (friday.today.bullish, friday.today.unclassified) == (0, 1)
    sunday = await media.stock("2330.TW", as_of=date(2026, 11, 29), days=7)
    assert next(p for p in sunday.history if p.date == date(2026, 11, 27)).bullish == 1
    assert [h.label for h in friday.headlines] == [None]  # raw rows hide a later label as well


async def test_existing_headlines_get_aggregates_on_the_first_cycle() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    old = datetime(2026, 11, 26, 3, tzinfo=UTC)
    await repo.upsert_news_items(
        [
            NewsItem(
                symbol="2330.TW",
                headline="台積電訂單創高",
                url="https://g.test/1",
                source="google_news_rss",
                published_at=old,
                retrieved_at=old,
                available_at=old,
            )
        ]
    )
    service = make_service(repo, Transport({}), llm)
    await service.run_cycle(NOW)
    [daily] = repo._nm_daily().values()
    assert (daily.symbol, daily.day, daily.count) == ("2330.TW", date(2026, 11, 26), 1)
    assert daily.available_at == NOW  # the label was written now
    again = make_service(repo, Transport({}), llm)
    await again.run_cycle(NOW + timedelta(minutes=1))
    assert len(repo._nm_daily()) == 1


# --- retention --------------------------------------------------------------------------------


async def test_retention_deletes_raw_headlines_but_keeps_the_aggregates() -> None:
    repo = await seeded_repo()
    repo.instruments["2330.TW"] = Instrument(symbol="2330.TW", name="台積電", market="TW")
    ancient = NOW - timedelta(days=200)
    await repo.upsert_news_items(
        [
            NewsItem(
                symbol="2330.TW",
                headline="台積電很久以前的新聞",
                url="https://g.test/old",
                source="google_news_rss",
                published_at=ancient,
                retrieved_at=ancient,
                available_at=ancient,
                sentiment_label="neutral",
                sentiment_score=0.0,
                classified_at=ancient,
            )
        ]
    )
    transport = three_feeds(
        {CNA: rss([("台積電今天的新聞", "https://cna.test/1", NOW - timedelta(hours=2))])}
    )
    service = make_service(repo, transport, None, news_retention_days=180)
    await repo.append_news_daily(
        [
            aggregate_day(
                "2330.TW",
                ancient.date(),
                [raw("台積電很久以前的新聞", "google_news_rss", "neutral", ancient)],
            )
        ]  # type: ignore[list-item]
    )
    old_feed_row = FeedNewsItem(
        symbol="2330.TW",
        headline="台積電很久以前的快訊",
        headline_hash="old",
        url="https://cna.test/old",
        source="rss:cna.com.tw",
        published_at=ancient,
        available_at=ancient,
    )
    await repo.upsert_feed_news([old_feed_row])
    report = await service.run_cycle(NOW)
    # only the new whole-feed table has a retention; the pre-existing per-company news_items
    # (read by news history and backtests) is never purged
    assert report.purged == 1 and len(await repo.list_news_items("2330.TW")) == 1
    assert len(repo._nm_feed()) == 1
    assert any(r.day == ancient.date() for r in repo._nm_daily().values())
    assert (await service.run_cycle(NOW + timedelta(hours=1))).purged == 0  # once a day
