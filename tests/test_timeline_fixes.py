"""Review fixes of the timeline: scheduled previews, clarifications, date-only report times,
window-start linking, caching, off-loop linking and the smaller rules."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from timeline_support import MONDAY, NAME, SYMBOL, at, feed, material, price_rows

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import timeline as timeline_module
from quant_signal.application.timeline import NOTES, TimelineService
from quant_signal.infrastructure.memory import MemoryQuantRepository

HOUR = timedelta(hours=1)
AS_OF = MONDAY + timedelta(days=17)  # the Thursday after the second seeded week
BUYBACK = "公告本公司董事會決議買回庫藏股"


async def repository(events=(), items=(), prices=None) -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(prices if prices is not None else price_rows())
    await repo.upsert_market_events(list(events))
    await repo.upsert_feed_news(list(items))
    return repo


async def groups_of(repo, days: int = 30):
    return (await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=days, limit=200)).groups


# --- 1: scheduled events and clarifications ----------------------------------------------------


async def test_a_routine_preview_three_days_before_a_monthly_revenue_announcement_is_not_linked():
    revenue = material("r", "公告本公司115年10月份自結合併營收", at(9, 9, 30))
    preview = feed(1, f"{NAME}9月營收創高 法人看好", at(7, 10))
    repo = await repository([revenue], [preview])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    assert [g.kind for g in timeline.groups if g.official] == ["official_only"]
    assert timeline.summary.media_first == 0
    listing = await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)
    assert listing.total == 0


async def test_a_monthly_revenue_report_must_name_the_announced_month():
    revenue = material("r", "公告本公司115年10月份自結合併營收", at(9, 9, 30))
    wrong = feed(1, f"{NAME}9月營收創高", at(9, 14))
    right = feed(2, f"{NAME}10月營收年增三成", at(9, 15))
    groups = await groups_of(await repository([revenue], [wrong, right]))
    linked = next(g for g in groups if g.kind == "linked")
    assert [m.url for m in linked.media] == ["https://zz.test/tl/2"]
    assert linked.label == "official_first"


async def test_a_clarification_has_its_own_label_and_stays_out_of_the_media_first_figures():
    reply = material("c", "澄清媒體報導有關減資傳聞", at(10, 9))
    report = feed(1, f"{NAME}減資傳聞再起 股價重挫", at(9, 20))
    repo = await repository([reply], [report])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    group = next(g for g in timeline.groups if g.official)
    assert (group.label, group.label_text) == ("clarification", "澄清媒體報導")
    assert group.lead_hours == 13.0
    summary = timeline.summary
    assert (summary.clarification, summary.media_first) == (1, 0)
    assert summary.median_lead_hours is None
    assert (await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)).total == 0


# --- 2: date-only report times -----------------------------------------------------------------


async def test_a_date_only_report_on_the_announcement_date_has_no_lead_and_its_own_label():
    event = material("e", BUYBACK, at(10, 9))
    report = feed(1, f"{NAME}買回庫藏股", at(10, 0))  # 00:00 Taipei: a date, no clock time
    repo = await repository([event], [report])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    group = next(g for g in timeline.groups if g.official)
    assert (group.label, group.label_text) == ("same_day", "同日")
    assert group.lead_hours is None and group.approximate
    assert timeline.summary.same_day == 1 and timeline.summary.median_lead_hours is None
    assert (await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)).total == 0


async def test_a_date_only_report_on_an_earlier_day_counts_from_the_end_of_that_day():
    event = material("e", BUYBACK, at(11, 9))
    report = feed(1, f"{NAME}買回庫藏股", at(9, 0))  # Wed 00:00: could be any time that day
    repo = await repository([event], [report])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    group = next(g for g in timeline.groups if g.official)
    # Wed end of day to Fri 09:00 is 33 hours, not the 57 the midnight stamp suggests
    assert (group.label, group.lead_hours, group.approximate) == ("media_first", 33.0, True)
    assert timeline.summary.media_first == 1 and timeline.summary.approximate == 1
    assert timeline.summary.median_lead_hours is None
    assert (await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)).total == 0


async def test_a_publisher_time_far_before_the_first_sighting_is_kept_but_approximate():
    event = material("e", BUYBACK, at(10, 16))
    old = feed(1, f"{NAME}買回庫藏股護盤", at(8, 10), seen_after_hours=40)
    repo = await repository([event], [old])
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    group = next(g for g in timeline.groups if g.official)
    assert group.media[0].approximate and group.media[0].at == old.published_at
    assert group.approximate and group.label == "media_first"
    assert timeline.summary.median_lead_hours is None
    assert (await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)).total == 0
    # a normal collection delay is not flagged
    normal = feed(2, f"{NAME}買回庫藏股護盤", at(8, 10), seen_after_hours=8)
    repo = await repository([event], [normal])
    group = next(g for g in await groups_of(repo) if g.official)
    assert not group.media[0].approximate and not group.approximate
    assert (await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)).total == 1


# --- 3: the start of the window ----------------------------------------------------------------


async def test_a_report_about_an_announcement_just_before_the_window_is_not_given_to_a_later_one():
    older = material("old", BUYBACK, at(10, 9))
    newer = material("new", BUYBACK + "第二次", at(14, 9))
    report = feed(1, f"{NAME}買回庫藏股", at(11, 9))  # 1 day after `older`, 3 days before `newer`
    repo = await repository([older, newer], [report])
    # the window starts Fri at 00:00: `older` (Thu) is outside, `newer` is inside
    timeline = await TimelineService(repo).stock(SYMBOL, as_of=MONDAY + timedelta(days=18), days=4)
    assert [g.kind for g in timeline.groups if g.official] == ["official_only"]
    assert timeline.summary.official_events == 1 and timeline.summary.with_media == 0


# --- 4: cost ------------------------------------------------------------------------------------


async def test_the_market_list_is_capped_at_30_days_and_pages_share_one_linking(monkeypatch):
    event = material("e", BUYBACK, at(10, 16))
    report = feed(1, f"{NAME}買回庫藏股護盤", at(8, 10))
    repo = await repository([event], [report])
    calls = {"media": 0, "mean": 0}
    original_media, original_mean = repo.media_raw_rows, repo.timeline_market_mean

    async def counting_media(**kwargs):
        calls["media"] += 1
        return await original_media(**kwargs)

    async def counting_mean(start, as_of):
        calls["mean"] += 1
        return await original_mean(start, as_of)

    monkeypatch.setattr(repo, "media_raw_rows", counting_media)
    monkeypatch.setattr(repo, "timeline_market_mean", counting_mean)
    service = TimelineService(repo)
    first = await service.media_first(as_of=AS_OF, days=90, min_hours=6)
    assert first.days == 30 and first.total == 1
    again = await service.media_first(as_of=AS_OF, days=90, min_hours=6, offset=1)
    assert again.rows == [] and calls["media"] == 1
    # another min_hours is another key
    await service.media_first(as_of=AS_OF, days=90, min_hours=7)
    assert calls["media"] == 2
    # the all-market average is read once for the same (start, as_of), whoever asks
    assert calls["mean"] == 1
    await service.stock(SYMBOL, as_of=AS_OF, days=30)
    await service.stock(SYMBOL, as_of=AS_OF, days=30)
    assert calls["mean"] == 1
    await service.stock(SYMBOL, as_of=AS_OF, days=45)  # another start, another series
    assert calls["mean"] == 2


async def test_the_linking_runs_off_the_event_loop(monkeypatch):
    seen: list[int] = []
    original = timeline_module.build_groups

    def spy(*args, **kwargs):
        seen.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(timeline_module, "build_groups", spy)
    event = material("e", BUYBACK, at(10, 16))
    repo = await repository([event], [feed(1, f"{NAME}買回庫藏股", at(11, 9))])
    await TimelineService(repo).stock(SYMBOL, as_of=AS_OF, days=30)
    await TimelineService(repo).media_first(as_of=AS_OF, days=30, min_hours=1)
    assert seen and threading.get_ident() not in seen


def test_the_market_route_refuses_more_than_30_days():
    async def provide():
        yield MemoryQuantRepository()

    app.dependency_overrides[get_repository] = provide
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    try:
        client = TestClient(app)
        assert client.get("/api/v1/market/timeline/media-first?days=31").status_code == 422
        assert client.get("/api/v1/market/timeline/media-first?days=30").status_code == 200
    finally:
        app.dependency_overrides.clear()


# --- 5: wording ---------------------------------------------------------------------------------


def test_the_notes_say_a_headline_match_cannot_show_who_knew_what():
    text = "\n".join(NOTES)
    assert "預告" in text and "澄清" in text and "誰先知道" in text
    for loaded in ("消息先於公告", "股價的反應"):
        assert loaded not in text


# --- 6: smaller rules ---------------------------------------------------------------------------


async def test_an_unscheduled_closure_reads_as_closed():
    closed_day = MONDAY + timedelta(days=9)  # a Wednesday nobody traded
    rows = [r for r in price_rows() if r.trading_date != closed_day]
    event = material("e", BUYBACK, at(9, 10))
    repo = await repository([event], [], prices=rows)
    group = next(g for g in await groups_of(repo) if g.official)
    assert group.session == closed_day and group.price.closed
    assert group.price.session_return_pct is None
    # a session that simply has no price yet is not a closure
    later = await repository([material("e", BUYBACK, at(17, 10))], [])
    timeline = await TimelineService(later).stock(SYMBOL, as_of=MONDAY + timedelta(days=17))
    assert not next(g for g in timeline.groups if g.official).price.closed


async def test_two_sources_for_one_symbol_and_day_count_once_in_the_market_average():
    rows = price_rows()
    duplicate = [
        r.model_copy(update={"source": "other", "available_at": r.available_at - HOUR})
        for r in rows
        if r.symbol == SYMBOL
    ]
    repo = await repository(prices=[*rows, *duplicate])
    mean = await repo.timeline_market_mean(MONDAY, MONDAY + timedelta(days=7))
    assert mean[MONDAY + timedelta(days=1)] == pytest.approx(0.1 / 3)
    stock = await repo.timeline_stock_prices([SYMBOL], MONDAY, MONDAY + timedelta(days=7))
    assert len(stock[SYMBOL]) == len({d for d, _, _ in stock[SYMBOL]})
