"""The timeline service and routes on the in-memory repository (the Postgres twin is in
``test_timeline_postgres.py``)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from timeline_support import MONDAY, NAME, SYMBOL, events, feed, media, posts, price_rows

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application.stocks import StockNotFound
from quant_signal.application.timeline import TimelineService
from quant_signal.infrastructure.memory import MemoryQuantRepository

AS_OF = MONDAY + timedelta(days=7)  # the Monday after the seeded week


@pytest.fixture
async def repo() -> MemoryQuantRepository:
    repository = MemoryQuantRepository()
    await repository.upsert_market_stock_days(price_rows())
    await repository.upsert_market_events(events())
    await repository.upsert_feed_news(media())
    await repository.add_social_posts(posts())
    return repository


def group(timeline, official_key: str):
    return next(g for g in timeline.groups if g.official and g.official.key.endswith(official_key))


async def test_media_that_came_first_is_linked_labelled_and_priced(repo) -> None:
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    assert timeline.name == NAME
    buyback = group(timeline, ":e1")
    assert buyback.kind == "linked"
    assert [m.url for m in buyback.media] == ["https://zz.test/tl/1", "https://zz.test/tl/2"]
    assert (buyback.label, buyback.label_text) == ("media_first", "先見報")
    assert buyback.lead_hours == 30.0
    # the announcement was after the close on Tuesday, the first report was Monday morning
    assert buyback.official.session == MONDAY + timedelta(days=2)
    assert buyback.session == MONDAY
    assert buyback.official.time_basis == "announced" and buyback.media[0].time_basis == "published"
    assert buyback.official.category == "buyback" and buyback.official.polarity == "positive"
    # the price context: Monday's own move is flat, the five sessions after it hold the +10% jump
    price = buyback.price
    assert price.session == MONDAY and price.session_return_pct == 0.0
    assert price.before.sessions == 0
    assert (price.after.sessions, price.after.stock_pct) == (5, 10.0)
    assert price.after.market_pct == pytest.approx(3.33)
    assert price.after.excess_pct == pytest.approx(6.67)


async def test_an_announcement_the_media_followed_and_a_weekend_report(repo) -> None:
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    revenue = group(timeline, ":e2")
    assert (revenue.label, revenue.label_text) == ("official_first", "先公告")
    assert revenue.lead_hours == -24.5
    fri = MONDAY + timedelta(days=4)
    assert revenue.session == fri
    # the Saturday report falls into Monday's session
    assert revenue.media[0].session == MONDAY + timedelta(days=7)
    # three sessions before (Tue-Thu, holding the jump) and only one after: the data stops
    assert (revenue.price.before.sessions, revenue.price.before.stock_pct) == (3, 10.0)
    assert (revenue.price.after.sessions, revenue.price.after.expected) == (1, 5)


async def test_unlinked_reports_stand_alone_and_summary_counts(repo) -> None:
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    alone = [g for g in timeline.groups if g.kind == "media_only"]
    assert sorted(g.media[0].url for g in alone) == [
        "https://zz.test/tl/3",
        "https://zz.test/tl/4",  # an ETF round-up that mentions a buyback
    ]
    assert alone[0].label is None and alone[0].lead_hours is None
    summary = timeline.summary
    assert (summary.official_events, summary.with_media) == (2, 2)
    assert (summary.media_first, summary.official_first, summary.simultaneous) == (1, 1, 0)
    assert summary.median_lead_hours == pytest.approx(2.8, abs=0.1)
    assert (summary.media_items, summary.unlinked_media) == (5, 2)
    assert timeline.total_groups == 4
    # newest group first
    assert [g.first_at for g in timeline.groups] == sorted(
        (g.first_at for g in timeline.groups), reverse=True
    )
    # forum activity is a daily count of original posts only
    assert [(c.date, c.posts) for c in timeline.crowd] == [(MONDAY + timedelta(days=1), 2)]


async def test_scope_official_and_the_limit(repo) -> None:
    service = TimelineService(repo)
    official = await service.stock(SYMBOL, as_of=AS_OF, days=30, scope="official")
    assert official.total_groups == 2 and all(g.official for g in official.groups)
    assert official.summary.unlinked_media == 2  # the summary still describes the whole window
    one = await service.stock(SYMBOL, as_of=AS_OF, days=30, limit=1)
    assert len(one.groups) == 1 and one.total_groups == 4


async def test_the_window_cuts_old_announcements(repo) -> None:
    # 2 days back from the Monday after: only the revenue announcement (Friday) is inside
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=4)
    assert timeline.summary.official_events == 1
    assert group(timeline, ":e2").kind == "linked"


async def test_a_past_as_of_sees_only_what_was_known_then(repo) -> None:
    service = TimelineService(repo)
    # Monday evening: the first report exists, the announcement does not yet
    monday = await service.stock(SYMBOL, as_of=MONDAY, days=30)
    assert monday.summary.official_events == 0
    assert [g.kind for g in monday.groups] == ["media_only"]
    assert monday.groups[0].media[0].url == "https://zz.test/tl/1"
    assert monday.groups[0].price.after.sessions == 0  # no session after Monday known yet
    # Tuesday evening: the announcement is out, linked to the only report before it; the
    # Wednesday report is not yet known and the price context stops at Tuesday
    tuesday = await service.stock(SYMBOL, as_of=MONDAY + timedelta(days=1), days=30)
    buyback = group(tuesday, ":e1")
    assert [m.url for m in buyback.media] == ["https://zz.test/tl/1"]
    assert buyback.lead_hours == 30.0
    assert (buyback.price.after.sessions, buyback.price.after.stock_pct) == (1, 10.0)
    # an announcement stays out until this system held it, whatever its own time says
    late = await TimelineService(repo).stock(SYMBOL, as_of=MONDAY + timedelta(days=1), days=30)
    assert late.summary.official_events == 1
    assert late.data_through is not None


async def test_a_report_dated_after_its_first_sighting_uses_the_first_sighting(repo) -> None:
    skewed = feed(9, f"{NAME}宣布庫藏股", media()[0].published_at + timedelta(hours=12))
    skewed = skewed.model_copy(update={"available_at": media()[0].published_at})
    await repo.upsert_feed_news([skewed])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=60)
    entry = next(m for g in timeline.groups for m in g.media if m.url.endswith("/9"))
    assert entry.time_basis == "first_seen"
    assert entry.at == skewed.available_at


async def test_an_unknown_symbol_is_not_found(repo) -> None:
    with pytest.raises(StockNotFound):
        await TimelineService(repo).stock("9999", as_of=AS_OF)


async def test_the_market_list_holds_announcements_the_media_beat_by_a_day(repo) -> None:
    service = TimelineService(repo)
    listing = await service.media_first(as_of=AS_OF, days=30)
    assert listing.total == 1 and len(listing.rows) == 1
    row = listing.rows[0]
    assert (row.symbol, row.name, row.lead_hours, row.media_count) == (SYMBOL, NAME, 30.0, 2)
    assert row.first_media.url == "https://zz.test/tl/1"
    # Monday and Tuesday sessions between the first report and the announcement's own session
    assert row.pre_move.sessions == 2 and row.pre_move.stock_pct == 10.0
    assert (await service.media_first(as_of=AS_OF, days=30, min_hours=31)).total == 0
    # paging past the end
    past = await service.media_first(as_of=AS_OF, days=30, offset=1)
    assert past.total == 1 and past.rows == []


async def test_the_routes(repo) -> None:
    async def provide():
        yield repo

    app.dependency_overrides[get_repository] = provide
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    try:
        client = TestClient(app)
        response = client.get(
            f"/api/v1/stocks/{SYMBOL}/timeline", params={"as_of": AS_OF.isoformat(), "days": 30}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["summary"]["official_events"] == 2
        assert body["groups"][0]["first_at"] >= body["groups"][-1]["first_at"]
        official = client.get(
            f"/api/v1/stocks/{SYMBOL}/timeline",
            params={"as_of": AS_OF.isoformat(), "scope": "official", "limit": 1},
        ).json()
        assert official["scope"] == "official" and len(official["groups"]) == 1
        assert client.get("/api/v1/stocks/9999/timeline").status_code == 404
        assert client.get(f"/api/v1/stocks/{SYMBOL}/timeline?days=0").status_code == 422
        listing = client.get(
            "/api/v1/market/timeline/media-first", params={"as_of": AS_OF.isoformat(), "days": 30}
        )
        assert listing.status_code == 200 and listing.json()["rows"][0]["symbol"] == SYMBOL
        too_many = client.get("/api/v1/market/timeline/media-first?limit=51")
        assert too_many.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_the_seed_is_what_the_assertions_assume() -> None:
    assert MONDAY.weekday() == 0 and date(2031, 3, 10).weekday() == 0
