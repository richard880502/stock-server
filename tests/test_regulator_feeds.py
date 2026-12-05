"""Regulator notices: parsing the real FSC samples, the polite schedule, storage and matching."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from media_support import NAMES, Transport, make_service, make_settings
from media_support import NOW as MEDIA_NOW
from regulator_support import (
    FEED_URLS,
    NOW,
    fixture,
    fsc_transport,
    make_regulator_service,
    notice,
    seeded_repo,
)

from quant_signal.application.news_feeds import media_policy, plan_polls, resolve_feeds
from quant_signal.application.regulator_feeds import (
    KIND_BY_SOURCE,
    PenalisedParty,
    RegulatorIngestService,
    match_symbols,
    parse_regulator_feed,
    regulator_policy,
    regulator_specs,
    rematch_symbols,
)
from quant_signal.domain.media import FeedState
from quant_signal.domain.regulator import STATE_SOURCE_PREFIX
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.news import FeedError
from quant_signal.settings import Settings

FETCHED = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)


# --- parsing the real samples ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "count", "newest_title", "newest_day", "newest_id", "oldest_day"),
    [
        (
            "press",
            4,
            "金融監督管理委員會證券期貨局每日新聞（115年12月4日）",
            date(2026, 12, 4),
            "News:202612040003",
            date(2023, 4, 17),
        ),
        (
            "announcement",
            3,
            "115年度本國銀行內部稽核座談會情形",
            date(2026, 12, 3),
            "Bulletin:202612030001",
            date(2024, 3, 4),
        ),
        (
            "penalty",
            3,
            None,
            date(2026, 9, 24),
            "Penalty:202609240002",
            date(2026, 7, 21),
        ),
        (
            "interpretation",
            3,
            "司法等機關向銀行查詢客戶存放款等相關資料之規定",
            date(2026, 12, 4),
            "NewsLaw:202612040001",
            date(2026, 11, 4),
        ),
    ],
)
def test_the_real_samples_parse(kind, count, newest_title, newest_day, newest_id, oldest_day):
    items = parse_regulator_feed(fixture(kind), kind=kind, fetched_at=FETCHED)
    assert len(items) == count
    first = items[0]
    assert (first.kind, first.published_on, first.external_id) == (kind, newest_day, newest_id)
    assert first.first_seen_at == FETCHED and first.source == "fsc"
    if newest_title:
        assert first.title == newest_title
    assert min(item.published_on for item in items) == oldest_day
    for item in items:
        # the feed escapes ``&`` twice inside CDATA; the stored link must be a clean URL
        assert "&amp;" not in item.url
        assert item.url.startswith("https://www.fsc.gov.tw/ch/home.jsp?id=")
        assert f"dataserno={item.external_id.split(':')[1]}" in item.url
        assert item.title == item.title.strip() and item.title
    assert len({item.external_id for item in items}) == count


def test_a_press_item_with_an_empty_body_still_counts() -> None:
    items = parse_regulator_feed(fixture("press"), kind="press", fetched_at=FETCHED)
    assert "115年11月外資新聞稿" in [item.title for item in items]


def test_the_penalty_sample_is_real_text() -> None:
    items = parse_regulator_feed(fixture("penalty"), kind="penalty", fetched_at=FETCHED)
    assert items[0].title.startswith("台灣人壽保險股份有限公司")
    assert "罰鍰" in items[0].title


def _feed(*items: str) -> str:
    return '<?xml version="1.0"?><rss version="2.0"><channel>' + "".join(items) + "</channel></rss>"


def _item(
    title="標題",
    link="https://www.fsc.gov.tw/x?dtable=News&amp;dataserno=1",
    date="Fri, 04 Dec 2026 00:00:00 GMT",
) -> str:
    return f"<item><title>{title}</title><link>{link}</link><pubDate>{date}</pubDate></item>"


def test_a_date_only_pubdate_is_the_publishers_own_day() -> None:
    items = parse_regulator_feed(_feed(_item()), kind="press", fetched_at=FETCHED)
    assert items[0].published_on == date(2026, 12, 4)  # not shifted by the GMT label


def test_a_pubdate_with_a_time_is_read_in_taipei_time() -> None:
    late = _item(date="Fri, 04 Dec 2026 17:30:00 GMT")  # 01:30 on the 5th in Taipei
    items = parse_regulator_feed(_feed(late), kind="press", fetched_at=FETCHED)
    assert items[0].published_on == date(2026, 12, 5)


def test_a_future_date_is_clamped_to_the_fetch_day() -> None:
    future = _item(date="Tue, 01 Dec 2037 00:00:00 GMT")
    items = parse_regulator_feed(_feed(future), kind="press", fetched_at=FETCHED)
    assert items[0].published_on == date(2026, 12, 5)


def test_unusable_items_are_dropped_and_a_hostile_document_is_refused() -> None:
    document = _feed(
        _item(title=""),
        _item(link=""),
        _item(link="javascript:alert(1)"),
        _item(date="not a date"),
        _item(title="好的"),
    )
    assert [i.title for i in parse_regulator_feed(document, kind="press", fetched_at=FETCHED)] == [
        "好的"
    ]
    with pytest.raises(FeedError):
        parse_regulator_feed(
            '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss><channel/></rss>',
            kind="press",
            fetched_at=FETCHED,
        )


def test_an_item_without_the_feeds_own_record_number_gets_a_stable_hash_id() -> None:
    link = "https://www.fsc.gov.tw/other/page"
    first = parse_regulator_feed(_feed(_item(link=link)), kind="press", fetched_at=FETCHED)[0]
    again = parse_regulator_feed(_feed(_item(link=link)), kind="press", fetched_at=FETCHED)[0]
    assert first.external_id == again.external_id and len(first.external_id) == 40


# --- matching a penalty to a listed company ------------------------------------------------


PARTY_NAMES = {
    **NAMES,
    "2887.TW": "台新金",
    "5880.TW": "合庫金",
    "2890.TW": "永豐金",
    "2880.TW": "華南金",
    "2801.TW": "彰銀",
}


def _linked(title: str) -> list[str]:
    return match_symbols(notice(title=title), PenalisedParty(PARTY_NAMES))


def test_a_penalty_is_linked_only_to_the_company_it_is_about() -> None:
    assert _linked("鴻海股份有限公司違反證券交易法處分案") == ["2317.TW"]
    assert _linked("鴻海公司違反證券交易法處分案") == ["2317.TW"]
    # lead-ins before the name are fine
    for lead in ("對", "核處", "裁處", "本會對", "金管會對", "對於"):
        assert _linked(f"{lead}鴻海股份有限公司違反證券交易法") == ["2317.TW"], lead
    # 臺 and 台 are the same character to a reader
    assert _linked("台積電股份有限公司違反證券交易法") == ["2330.TW"]
    assert _linked("臺灣大哥大股份有限公司違反") == []


def test_a_name_that_is_not_the_penalised_party_gets_no_link() -> None:
    # a subsidiary of the listed holding company
    assert _linked("永豐金證券股份有限公司違反證券管理法令處分案") == []
    assert _linked("永豐金控股股份有限公司違反洗錢防制法") == []
    assert _linked("華南金創業投資股份有限公司違反") == []
    # the auditor, underwriter or fund manager that merely names the company
    assert _linked("安永聯合會計師事務所辦理鴻海股份有限公司財務報告查核") == []
    assert _linked("某證券股份有限公司辦理鴻海股份有限公司承銷案") == []
    assert _linked("某投信公司管理之鴻海基金違反") == []
    # the company is not at the start, or the ending is missing
    assert _linked("違反證券交易法案：鴻海股份有限公司") == []
    assert _linked("鴻海精密工業股份有限公司違反證券交易法") == []
    assert _linked("鴻海集團違反證券交易法") == []
    # two parties, or a subsidiary of the named company
    assert _linked("鴻海股份有限公司及台積電股份有限公司違反") == []
    assert _linked("鴻海股份有限公司之子公司違反") == []


def test_a_short_name_shared_by_two_symbols_gets_no_link() -> None:
    party = PenalisedParty({**PARTY_NAMES, "2318.TW": "鴻海", "9999.TWO": "鴻海"})
    assert match_symbols(notice(title="鴻海股份有限公司違反證券交易法"), party) == []


def test_a_title_naming_more_than_five_companies_is_filed_under_none() -> None:
    names = ("台積電", "鴻海", "聯發科", "國泰金", "中信金", "長榮", "大同")
    title = "、".join(f"{name}股份有限公司" for name in names) + "違反證券交易法"
    assert _linked(title) == []  # not under the first five either


def test_the_real_penalty_samples_link_nowhere() -> None:
    real = parse_regulator_feed(fixture("penalty"), kind="penalty", fetched_at=FETCHED)
    # 台灣人壽, 合作金庫商業銀行 and 台新綜合證券 are not listed short names (台新金, 合庫金)
    assert [match_symbols(item, PenalisedParty(PARTY_NAMES)) for item in real] == [[], [], []]
    # a two-character listed name inside another word is not the company
    assert _linked("大同小異的處分案") == []


def test_only_penalties_are_matched() -> None:
    party = PenalisedParty(NAMES)
    for kind in ("press", "announcement", "interpretation"):
        assert match_symbols(notice(kind=kind, title="鴻海股份有限公司"), party) == []


# --- the schedule: same guard, own budget -----------------------------------------------------


def _at(hour: int, minute: int = 0) -> datetime:
    """A Monday 2026-12-07 Taipei wall-clock time as an aware UTC datetime."""
    return datetime(2026, 12, 7, hour, minute, tzinfo=UTC) - timedelta(hours=8)


async def test_one_day_of_polling_is_three_polls_of_four_feeds() -> None:
    repo, transport = MemoryQuantRepository(), fsc_transport()
    service = make_regulator_service(repo, transport)
    minute = _at(0, 0)
    while minute < _at(0, 0) + timedelta(days=1):
        await service.run_cycle(minute)
        minute += timedelta(minutes=1)
    assert len(transport.requests) == 12
    assert sorted(set(transport.requests)) == sorted(FEED_URLS.values())
    # 08:30, 12:30 and 16:30 Taipei, never at the open (08:55-09:10) or the close (13:20-13:40)
    states = await repo.feed_states()
    assert {s.requests_count for s in states} == {3}
    assert all(s.source.startswith(STATE_SOURCE_PREFIX) for s in states)


async def test_the_regulator_has_a_daily_budget_of_its_own() -> None:
    repo, transport = MemoryQuantRepository(), fsc_transport()
    service = make_regulator_service(repo, transport, regulator_feed_requests_per_day=5)
    for step in range(0, 600, 5):
        await service.run_cycle(_at(8, 30) + timedelta(minutes=step))
    assert len(transport.requests) == 5


async def test_media_and_regulator_budgets_do_not_eat_each_other() -> None:
    settings = Settings(_env_file=None)
    repo, transport = MemoryQuantRepository(), fsc_transport()
    # the media feeds' daily budget is used up
    await repo.save_feed_state(
        FeedState(
            url="https://x.test/rss",
            source="rss:x.test",
            requests_day=date(2026, 12, 7),
            requests_count=settings.news_feed_requests_per_day,
        )
    )
    report = await make_regulator_service(repo, transport).run_cycle(NOW)
    assert report.polled == 4 and report.requests_today == 4
    # and the regulator's own requests are not counted against the media budget
    media = [s for s in await repo.feed_states() if not s.source.startswith(STATE_SOURCE_PREFIX)]
    assert sum(s.requests_count for s in media) == settings.news_feed_requests_per_day
    specs = regulator_specs()
    assert plan_polls(specs, [], NOW, settings, regulator_policy(settings)) == specs
    assert plan_polls(specs, [], NOW, settings, media_policy(settings)) == specs  # same window
    assert regulator_policy(settings).poll_minutes == 240
    assert {KIND_BY_SOURCE[spec.source] for spec in specs} == set(FEED_URLS)


async def test_a_blocked_feed_is_left_alone_and_the_others_still_load() -> None:
    repo, transport = MemoryQuantRepository(), fsc_transport()
    transport.status[FEED_URLS["penalty"]] = 403
    service = make_regulator_service(repo, transport)
    report = await service.run_cycle(NOW)
    assert (report.polled, report.blocked, report.ok) == (4, 1, 3)
    assert report.stored == 10  # 4 + 3 + 3 from the three feeds that answered
    states = {s.source: s for s in await repo.feed_states()}
    blocked = states["fsc:penalty"]
    assert blocked.last_status == "blocked" and blocked.blocked_until is not None
    # a minute later, an hour later and 3 hours later: not asked again
    for later in (1, 60, 180):
        await service.run_cycle(NOW + timedelta(minutes=later))
    assert transport.requests.count(FEED_URLS["penalty"]) == 1


async def test_a_failing_feed_does_not_lose_the_items_already_stored() -> None:
    repo, transport = MemoryQuantRepository(), fsc_transport()
    service = make_regulator_service(repo, transport)
    await service.run_cycle(NOW)
    transport.status[FEED_URLS["press"]] = 500
    report = await service.run_cycle(NOW + timedelta(hours=4))
    assert report.errors == 1
    rows, total = await repo.list_regulator_notices(
        as_of=date(2026, 12, 8), cutoff=NOW + timedelta(days=1), limit=50
    )
    assert total == 13


# --- storage: stable identity, first-seen stamp, point in time --------------------------------


async def test_refetching_never_duplicates_and_keeps_the_first_seen_stamp() -> None:
    repo, transport = await seeded_repo(), fsc_transport()
    service = make_regulator_service(repo, transport)
    first = await service.run_cycle(NOW)
    assert (first.parsed, first.stored) == (13, 13)
    later = await service.run_cycle(NOW + timedelta(hours=4))
    assert (later.parsed, later.stored) == (13, 0)
    rows, total = await repo.list_regulator_notices(
        as_of=date(2026, 12, 8), cutoff=NOW + timedelta(days=1), limit=50
    )
    assert total == 13 and {row.first_seen_at for row in rows} == {NOW}
    assert {row.kind: sum(1 for r in rows if r.kind == row.kind) for row in rows} == {
        "press": 4,
        "announcement": 3,
        "penalty": 3,
        "interpretation": 3,
    }


CUTOFF = NOW + timedelta(days=1)
LATER = NOW + timedelta(days=10)


async def _linked_rows(repo, symbol: str, *, as_of: date, cutoff: datetime):
    return (
        await repo.list_regulator_notices(as_of=as_of, cutoff=cutoff, symbols=[symbol], limit=10)
    )[0]


async def test_a_stored_notice_is_never_touched_by_a_later_sighting() -> None:
    repo = MemoryQuantRepository()
    hit = notice(title="鴻海股份有限公司違反證券交易法處分案", symbols=["2317.TW"])
    assert await repo.upsert_regulator_notices([hit]) == 1
    other = hit.model_copy(update={"symbols": ["2330.TW"], "title": "changed"})
    assert await repo.upsert_regulator_notices([other]) == 0
    rows = await _linked_rows(repo, "2317.TW", as_of=date(2026, 12, 8), cutoff=CUTOFF)
    assert [r.symbols for r in rows] == [["2317.TW"]] and rows[0].title == hit.title
    # and an empty one stays empty: the poll never fills a link in later
    bare = notice(serial="2", title="鴻海股份有限公司違反證券交易法")
    await repo.upsert_regulator_notices([bare])
    await repo.upsert_regulator_notices([bare.model_copy(update={"symbols": ["2317.TW"]})])
    rows = await _linked_rows(repo, "2317.TW", as_of=date(2026, 12, 8), cutoff=CUTOFF)
    assert [r.external_id for r in rows] == ["Penalty:1"]


async def test_links_are_decided_when_first_stored_against_the_names_of_that_day() -> None:
    repo = await seeded_repo({"2330.TW": "台積電"})  # 鴻海 is not listed yet
    body = _feed(
        _item(
            title="鴻海股份有限公司違反證券交易法處分案",
            link="https://www.fsc.gov.tw/ch/home.jsp?dtable=Penalty&amp;dataserno=9",
        )
    )
    service = make_regulator_service(repo, fsc_transport({FEED_URLS["penalty"]: body}))
    assert (await service.run_cycle(NOW)).linked == 0
    # 鴻海 gets listed (and the name list is refreshed); the next polls must not link the
    # old penalty to it
    service._index = None
    repo.news_universe_names = _names_with_2317(repo)
    report = await service.run_cycle(NOW + timedelta(hours=4))
    assert (report.stored, report.linked) == (0, 0)
    assert await _linked_rows(repo, "2317.TW", as_of=date(2026, 12, 20), cutoff=LATER) == []


def _names_with_2317(repo):
    original = repo.news_universe_names

    async def names():
        return {**await original(), "2317.TW": "鴻海"}

    return names


async def test_a_rematch_overwrites_and_is_invisible_before_its_own_date() -> None:
    repo = MemoryQuantRepository()
    right = notice(serial="1", title="鴻海股份有限公司違反證券交易法", symbols=["2317.TW"])
    wrong = notice(serial="2", title="永豐金證券股份有限公司違反證券交易法", symbols=["2890.TW"])
    await repo.upsert_regulator_notices([right, wrong])
    names = dict(PARTY_NAMES)
    repo.news_universe_names = _constant(names)

    factory = _factory(repo)
    examined, changed = await rematch_symbols(factory, LATER)
    assert (examined, changed) == (2, 1)  # the wrong link is removed, the right one stays
    as_of = date(2026, 12, 20)
    assert await _linked_rows(repo, "2890.TW", as_of=as_of, cutoff=LATER) == []
    kept = await _linked_rows(repo, "2317.TW", as_of=as_of, cutoff=LATER)
    assert [r.symbols_matched_at for r in kept] == [NOW]
    # a second run changes nothing
    assert await rematch_symbols(factory, LATER + timedelta(days=1)) == (2, 0)


async def test_a_link_made_after_as_of_is_not_shown_as_of_that_day() -> None:
    repo = MemoryQuantRepository()
    late = notice(title="鴻海股份有限公司違反證券交易法", symbols=["2317.TW"]).model_copy(
        update={"symbols_matched_at": NOW + timedelta(days=5)}
    )
    await repo.upsert_regulator_notices([late])
    early = (date(2026, 12, 8), NOW + timedelta(days=1))
    seen_then, _ = await repo.list_regulator_notices(as_of=early[0], cutoff=early[1], limit=10)
    assert [r.symbols for r in seen_then] == [[]]  # the notice, but not its link
    assert await _linked_rows(repo, "2317.TW", as_of=early[0], cutoff=early[1]) == []
    rows = await _linked_rows(repo, "2317.TW", as_of=date(2026, 12, 20), cutoff=LATER)
    assert [r.symbols for r in rows] == [["2317.TW"]]


def _constant(names):
    async def get():
        return names

    return get


def _factory(repo):
    @asynccontextmanager
    async def scope():
        yield repo

    return scope


async def test_a_penalty_naming_a_listed_company_is_stored_with_its_symbol() -> None:
    repo = await seeded_repo()
    body = _feed(
        _item(
            title="鴻海股份有限公司違反證券交易法處分案",
            link="https://www.fsc.gov.tw/ch/home.jsp?dtable=Penalty&amp;dataserno=9",
        )
    )
    transport = fsc_transport({FEED_URLS["penalty"]: body})
    service = make_regulator_service(repo, transport)
    report = await service.run_cycle(NOW)
    assert (report.stored, report.linked) == (1, 1)
    rows, _ = await repo.list_regulator_notices(
        as_of=date(2026, 12, 8), cutoff=NOW + timedelta(days=1), symbols=["2317.TW"], limit=10
    )
    assert [r.title for r in rows] == ["鴻海股份有限公司違反證券交易法處分案"]


async def test_point_in_time_hides_what_was_not_yet_held_or_not_yet_published() -> None:
    repo = MemoryQuantRepository()
    seen = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)  # 14:00 Taipei on Fri 12/05
    await repo.upsert_regulator_notices(
        [
            notice(serial="1", day=date(2026, 12, 3), seen=seen),
            notice(serial="2", day=date(2026, 12, 5), seen=seen),
            notice(serial="3", day=date(2026, 12, 8), seen=seen + timedelta(days=3)),
        ]
    )

    async def ids(as_of: date, **kw) -> list[str]:
        cutoff = datetime(as_of.year, as_of.month, as_of.day, 15, 59, 59, tzinfo=UTC)  # 23:59 TPE
        rows, _ = await repo.list_regulator_notices(as_of=as_of, cutoff=cutoff, limit=10, **kw)
        return [r.external_id for r in rows]

    assert await ids(date(2026, 12, 4)) == []  # held only from the 5th
    assert await ids(date(2026, 12, 5)) == ["Penalty:2", "Penalty:1"]
    assert await ids(date(2026, 12, 7)) == ["Penalty:2", "Penalty:1"]  # #3 not held yet
    assert await ids(date(2026, 12, 8)) == ["Penalty:3", "Penalty:2", "Penalty:1"]
    # an item first held tomorrow is invisible however far the as_of reaches back
    assert await ids(date(2026, 12, 9), end=date(2026, 12, 5)) == ["Penalty:2", "Penalty:1"]


# --- only the commission's own hosts -------------------------------------------------------------


@pytest.mark.parametrize(
    "link, kept",
    [
        ("https://www.fsc.gov.tw/ch/home.jsp?dtable=News&amp;dataserno=1", True),
        ("http://www.fsc.gov.tw/x", True),
        ("https://law.fsc.gov.tw/x", True),
        ("https://fsc.gov.tw/x", True),
        ("https://evil.example/x", False),
        ("https://www.fsc.gov.tw.evil.example/x", False),
        ("https://evilfsc.gov.tw/x", False),
        ("https://example.com/fsc.gov.tw", False),
        ("https://user@evil.example/www.fsc.gov.tw", False),
        ("ftp://www.fsc.gov.tw/x", False),
        ("javascript:alert(1)", False),
    ],
)
def test_a_notice_link_must_be_on_an_fsc_host(link: str, kept: bool) -> None:
    items = parse_regulator_feed(_feed(_item(link=link)), kind="press", fetched_at=FETCHED)
    assert bool(items) is kept


async def test_a_redirect_away_from_the_commission_is_discarded_unread() -> None:
    import httpx

    from quant_signal.infrastructure.providers.news import RssFeedProvider

    url = FEED_URLS["press"]
    read: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        read.append(str(request.url))
        if request.url.host == "www.fsc.gov.tw":
            return httpx.Response(302, headers={"location": "https://elsewhere.test/feed"})
        return httpx.Response(200, content=_feed(_item()).encode())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    provider = RssFeedProvider([], client=client)
    repo = MemoryQuantRepository()

    @asynccontextmanager
    async def scope():
        yield repo

    service = RegulatorIngestService(scope, provider, make_settings(), sleep=_no_sleep)
    report = await service.run_cycle(NOW)
    assert report.errors == 4 and report.parsed == 0 and report.stored == 0
    assert (await repo.list_regulator_notices(as_of=date(2026, 12, 8), cutoff=CUTOFF, limit=5))[
        1
    ] == 0
    assert url in read and all(
        r.startswith("https://www.fsc.gov.tw/") or r == "https://elsewhere.test/feed" for r in read
    )


async def _no_sleep(_: float) -> None:
    return None


# --- the charge is saved before the request ------------------------------------------------------


async def test_a_request_whose_charge_cannot_be_saved_is_not_sent() -> None:
    repo, transport = MemoryQuantRepository(), fsc_transport()

    async def broken(state):
        raise RuntimeError("database is down")

    repo.save_feed_state = broken
    report = await make_regulator_service(repo, transport).run_cycle(NOW)
    assert transport.requests == [] and report.polled == 0
    assert report.stored == 0


# --- media feeds configuration can never carry the commission's text ----------------------------


def test_the_media_feed_list_drops_the_commissions_hosts(caplog) -> None:
    settings = make_settings(
        news_feed_urls=(
            "https://www.fsc.gov.tw/RSS/Messages?serno=201202290003&language=chinese,"
            "https://law.fsc.gov.tw/x.xml,https://fsc.gov.tw/y,https://ok.example/rss"
        )
    )
    with caplog.at_level("WARNING", logger="quant_signal.application.news_feeds"):
        urls = [spec.url for spec in resolve_feeds(settings)]
    assert "https://ok.example/rss" in urls
    assert not any("fsc.gov.tw" in url for url in urls)
    assert caplog.text.count("ignoring feed") == 3


# --- the guard logs under the caller's logger ----------------------------------------------------


async def test_warnings_keep_their_loggers_and_wording(caplog) -> None:
    from quant_signal.application.news_media import logger as media_logger

    repo, transport = MemoryQuantRepository(), fsc_transport()
    transport.status[FEED_URLS["press"]] = 500
    with caplog.at_level("WARNING"):
        await make_regulator_service(repo, transport).run_cycle(NOW)
    assert any(
        r.name == "quant_signal.application.regulator_feeds"
        and r.getMessage().startswith("regulator feed ")
        for r in caplog.records
    )
    caplog.clear()

    media_repo = await seeded_repo()
    media_transport = Transport()
    media_transport.status[next(iter(media_transport.bodies))] = 500
    with caplog.at_level("WARNING"):
        await make_service(media_repo, media_transport, None).run_cycle(MEDIA_NOW)
    media = [r for r in caplog.records if r.getMessage().startswith("news feed ")]
    assert media and {r.name for r in media} == {media_logger.name}
    assert media_logger.name == "quant_signal.application.news_media"


# --- tie order is the same in memory and in Postgres ---------------------------------------------


async def test_ties_are_ordered_by_plain_code_point_order() -> None:
    repo = MemoryQuantRepository()
    await repo.upsert_regulator_notices(
        [
            notice("penalty", "a", "t"),
            notice("penalty", "B", "t"),
            notice("penalty", "_", "t"),
            notice("announcement", "9", "t"),
        ]
    )
    rows, _ = await repo.list_regulator_notices(as_of=date(2026, 12, 8), cutoff=CUTOFF, limit=10)
    # same day, same stamp: kind descending, then external_id descending, as bytes
    assert [(r.kind, r.external_id) for r in rows] == [
        ("penalty", "Penalty:a"),
        ("penalty", "Penalty:_"),
        ("penalty", "Penalty:B"),
        ("announcement", "Bulletin:9"),
    ]
