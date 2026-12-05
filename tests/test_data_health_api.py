"""The data-health routes (fake repository): shape, cache, validation and who may call."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest import data_health as route
from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, _get_repository, require_principal
from quant_signal.application.data_health_ports import DailySeries, SourceFacts
from quant_signal.quant.paper_calendar import is_trading_day
from quant_signal.settings import get_settings


class FakeRepository:
    def __init__(self) -> None:
        self.reads = 0

    async def health_daily_counts(self, measures, start, end):
        self.reads += 1
        out = {}
        for key in measures:
            counts = {}
            day = start
            while day <= end:
                if is_trading_day(day) and day < date.today():
                    counts[day] = 100
                day += timedelta(days=1)
            out[key] = DailySeries(counts=counts)
        return out

    async def health_period_counts(self, measures):
        return {key: {} for key in measures}

    async def health_closed_days(self, start, end):
        return set()

    async def health_source_facts(self, start, end, today):
        return SourceFacts()


@pytest.fixture
def repo():
    return FakeRepository()


@pytest.fixture
def client(repo):
    route.clear_cache()

    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[_get_repository] = override
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    route.clear_cache()


def test_the_report_has_the_catalogue_a_window_and_the_sources(client) -> None:
    response = client.get("/api/v1/data-health")

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["days"]) == 30
    assert body["overall"] in ("ok", "watch", "alert")
    assert body["overall_label"] in ("正常", "留意", "異常")
    keys = [d["key"] for d in body["datasets"]]
    assert "market_prices" in keys and "ptt_stock" in keys and len(keys) == len(set(keys))
    first = body["datasets"][0]
    assert len(first["days"]) == 30
    assert {"key", "name", "level", "latest_date", "age_sessions", "missing_run"} <= set(first)
    assert {c["status"] for c in first["days"]} <= {
        "complete", "partial", "missing", "not_expected", "pending",
    }  # fmt: skip
    assert any(s["key"] == "ptt_stock" and s["mode"] == "requests" for s in body["sources"])
    assert all(len(s["days"]) == 30 for s in body["sources"])


def test_days_is_validated_and_sets_the_window(client) -> None:
    assert len(client.get("/api/v1/data-health", params={"days": 7}).json()["days"]) == 7
    assert client.get("/api/v1/data-health", params={"days": 0}).status_code == 422
    assert client.get("/api/v1/data-health", params={"days": 91}).status_code == 422


def test_the_status_route_is_small_and_the_answer_is_cached(client, repo) -> None:
    status = client.get("/api/v1/data-health/status")
    assert status.status_code == 200
    body = status.json()
    assert set(body) == {
        "as_of", "overall", "overall_label", "summary", "problem_count", "problems",
    }  # fmt: skip
    assert len(body["problems"]) <= 8
    reads = repo.reads
    client.get("/api/v1/data-health/status")
    client.get("/api/v1/data-health")  # the same 30-day report: still the cached one
    assert repo.reads == reads


def test_the_routes_need_a_principal(repo, monkeypatch) -> None:
    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[_get_repository] = override
    try:
        with TestClient(app) as c:
            monkeypatch.setattr(get_settings(), "api_auth_enabled", True)
            assert c.get("/api/v1/data-health").status_code == 401
            assert c.get("/api/v1/data-health/status").status_code == 401
    finally:
        app.dependency_overrides.clear()
