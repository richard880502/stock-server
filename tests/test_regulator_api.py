"""The regulator-notice read service and routes (memory repository, no network)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from regulator_support import notice

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application.regulator_queries import RegulatorService, symbol_variants
from quant_signal.infrastructure.memory import MemoryQuantRepository

# first held on Fri 2026-12-04 at 10:00 Taipei
SEEN = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)


async def seeded() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_regulator_notices(
        [
            notice("press", "1", "金管會新聞稿甲", date(2026, 12, 4), SEEN),
            notice("press", "2", "金管會新聞稿乙", date(2026, 12, 3), SEEN),
            notice("announcement", "3", "重要公告丙", date(2026, 12, 3), SEEN),
            notice("penalty", "4", "鴻海精密違反證券交易法", date(2026, 12, 2), SEEN, ["2317.TW"]),
            notice("penalty", "5", "某銀行內控缺失", date(2026, 12, 2), SEEN),
            notice("interpretation", "6", "函釋丁", date(2026, 11, 20), SEEN),
            # first held after the end of 12/04: invisible to a 12/04 reader
            notice("press", "7", "之後才抓到", date(2026, 12, 4), SEEN + timedelta(days=2)),
        ]
    )
    return repo


@pytest.fixture
def client():
    repo = asyncio.run(seeded())
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_the_list_is_newest_first_with_kind_labels_and_links(client) -> None:
    body = client.get("/api/v1/regulator/notices?as_of=2026-12-04").json()
    assert body["total"] == 6 and body["limit"] == 20 and body["offset"] == 0
    assert [i["title"] for i in body["items"]][:3] == [
        "金管會新聞稿甲",
        "金管會新聞稿乙",
        "重要公告丙",
    ]
    first = body["items"][0]
    assert set(first) == {
        "id",
        "kind",
        "kind_label",
        "title",
        "url",
        "published_on",
        "first_seen_at",
        "symbols",
    }
    assert (first["id"], first["kind_label"]) == ("press:News:1", "新聞稿")
    assert first["url"].startswith("https://www.fsc.gov.tw/")
    assert body["coverage_from"] == "2026-12-04" and body["notice"] is None


def test_filters_by_kind_symbol_and_dates(client) -> None:
    def titles(query: str) -> list[str]:
        body = client.get(f"/api/v1/regulator/notices?as_of=2026-12-04&{query}").json()
        return [i["title"] for i in body["items"]]

    assert set(titles("kind=penalty")) == {"鴻海精密違反證券交易法", "某銀行內控缺失"}
    assert titles("kind=penalty&symbol=2317.TW") == ["鴻海精密違反證券交易法"]
    assert titles("symbol=2317") == ["鴻海精密違反證券交易法"]  # a bare code finds .TW and .TWO
    assert titles("symbol=2330.TW") == []
    assert set(titles("start=2026-12-03&end=2026-12-03")) == {"金管會新聞稿乙", "重要公告丙"}
    assert titles("kind=interpretation&start=2026-12-01") == []


def test_paging_is_stable_and_total_is_before_paging(client) -> None:
    pages = [
        client.get(f"/api/v1/regulator/notices?as_of=2026-12-04&limit=4&offset={o}").json()
        for o in (0, 4)
    ]
    assert [p["total"] for p in pages] == [6, 6]
    ids = [i["id"] for p in pages for i in p["items"]]
    assert len(ids) == 6 and len(set(ids)) == 6


def test_a_past_as_of_shows_only_what_was_held_and_published_by_then(client) -> None:
    before = client.get("/api/v1/regulator/notices?as_of=2026-12-03").json()
    assert before["total"] == 0  # first held on 12/04
    assert before["notice"] is not None and "累積" in before["notice"]
    today = client.get("/api/v1/regulator/notices?as_of=2026-12-04").json()
    assert "之後才抓到" not in [i["title"] for i in today["items"]]
    later = client.get("/api/v1/regulator/notices?as_of=2026-12-07").json()
    assert later["total"] == 7 and later["items"][0]["title"] == "之後才抓到"


def test_daily_counts_per_kind(client) -> None:
    body = client.get(
        "/api/v1/regulator/notices/daily?as_of=2026-12-04&start=2026-12-01&end=2026-12-04"
    ).json()
    days = {d["date"]: d for d in body["days"]}
    assert list(days) == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert days["2026-12-02"] == {
        "date": "2026-12-02",
        "press": 0,
        "announcement": 0,
        "penalty": 2,
        "interpretation": 0,
        "total": 2,
    }
    assert days["2026-12-03"]["press"] == 1 and days["2026-12-03"]["announcement"] == 1
    assert days["2026-12-04"]["total"] == 1  # the late-held press release is not counted
    assert body["totals"] == {"press": 2, "announcement": 1, "penalty": 2, "interpretation": 0}
    one = client.get(
        "/api/v1/regulator/notices/daily?as_of=2026-12-04&start=2026-12-01&kind=penalty"
    ).json()
    assert one["totals"] == {"press": 0, "announcement": 0, "penalty": 2, "interpretation": 0}


def test_daily_defaults_to_the_last_30_days_and_is_capped(client) -> None:
    body = client.get("/api/v1/regulator/notices/daily?as_of=2026-12-04").json()
    assert (body["start"], body["end"], len(body["days"])) == ("2026-11-05", "2026-12-04", 30)
    wide = client.get(
        "/api/v1/regulator/notices/daily?as_of=2026-12-04&start=2020-01-01&end=2026-12-04"
    ).json()
    assert len(wide["days"]) == 366
    # the end is never later than as_of
    ahead = client.get("/api/v1/regulator/notices/daily?as_of=2026-12-03&end=2026-12-10").json()
    assert ahead["end"] == "2026-12-03"


def test_bad_parameters_are_rejected(client) -> None:
    assert client.get("/api/v1/regulator/notices?kind=other").status_code == 422
    assert client.get("/api/v1/regulator/notices?limit=0").status_code == 422
    assert client.get("/api/v1/regulator/notices?limit=201").status_code == 422
    assert client.get("/api/v1/regulator/notices?as_of=nope").status_code == 422


def test_an_empty_store_says_why() -> None:
    page = asyncio.run(RegulatorService(MemoryQuantRepository()).notices(as_of=date(2026, 12, 4)))
    assert page.total == 0 and page.coverage_from is None and "累積" in (page.notice or "")


def test_symbol_variants() -> None:
    assert symbol_variants(" 2330 ") == ["2330.TW", "2330.TWO"]
    assert symbol_variants("6488.two") == ["6488.TWO"]
