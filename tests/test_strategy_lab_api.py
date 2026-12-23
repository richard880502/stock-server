"""Strategy-lab REST routes: identity, status codes, quota, the contract shape."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from strategy_lab_support import GOOD_SPEC, ME, YOU, FakeLLM, ranked_market, studied_market, user

from quant_signal.adapters.rest import strategy_lab as routes
from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, _get_repository, require_principal
from quant_signal.application import factor_study as study_module
from quant_signal.application.llm_analysis import LLMProviderError
from quant_signal.application.strategy_lab import run_next_strategy
from quant_signal.domain.models import ApiKey
from quant_signal.settings import get_settings

BASE = "/api/v1/strategy-lab"


class Who:
    principal: Principal = Principal("user", user=user(ME))


class Setup:
    llm = FakeLLM(GOOD_SPEC)


def _build(repo, monkeypatch):
    Who.principal = Principal("user", user=user(ME))
    Setup.llm = FakeLLM(GOOD_SPEC)
    settings = get_settings()
    monkeypatch.setattr(type(settings), "llm_errors", lambda self: [])
    monkeypatch.setattr(routes, "create_llm_client", lambda _settings: Setup.llm)
    for function in (study_module.build_curves, study_module.build_hold_curves):
        monkeypatch.setattr(
            function, "__kwdefaults__", {**function.__kwdefaults__, "min_periods": 3}
        )

    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[_get_repository] = override  # the quota counter
    app.dependency_overrides[require_principal] = lambda: Who.principal


@pytest.fixture
async def client(monkeypatch):
    repo, _ = await studied_market()
    _build(repo, monkeypatch)
    with TestClient(app) as c:
        c.repo = repo
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
async def bare_client(monkeypatch):
    """A market whose factor study has not run: no stored history."""
    repo = await ranked_market()
    _build(repo, monkeypatch)
    with TestClient(app) as c:
        c.repo = repo
        yield c
    app.dependency_overrides.clear()


def _all_routes(client):
    run = str(uuid4())
    return [
        client.get(f"{BASE}/meta"),
        client.post(f"{BASE}/proposals", json={"goal": "高分股"}),
        client.post(f"{BASE}/runs", json={"spec": GOOD_SPEC}),
        client.get(f"{BASE}/runs"),
        client.get(f"{BASE}/runs/{run}"),
    ]


def test_api_keys_and_anonymous_callers_get_403_on_every_route(client) -> None:
    key = ApiKey.model_construct(id=uuid4(), name="tool")
    for principal in (Principal("api_key", api_key=key), Principal("anonymous")):
        Who.principal = principal
        for response in _all_routes(client):
            assert response.status_code == 403, response.request.url
            assert "Google" in response.json()["detail"]
    assert client.repo.strategy_runs == {} and Setup.llm.calls == []


def test_meta_has_the_panel_the_catalogue_and_the_limits(client) -> None:
    body = client.get(f"{BASE}/meta").json()
    assert set(body) == {
        "llm_enabled",
        "panel",
        "metrics",
        "hold_choices",
        "min_history_dates",
        "top_min",
        "top_max",
        "max_filters",
        "max_goal",
        "notes",
    }
    assert body["llm_enabled"] is True and body["panel"]["available"] is True
    assert body["panel"]["version"] == "screener_v3" and body["panel"]["sample_dates"] == 26
    assert set(body["metrics"][0]) == {
        "key",
        "label",
        "group",
        "unit",
        "kind",
        "description",
        "history_from",
        "history_dates",
    }
    assert body["min_history_dates"] == {"5": 7, "20": 22, "60": 62}


def test_a_proposal_is_queued_and_the_whole_flow_reads_back(client) -> None:
    response = client.post(f"{BASE}/proposals", json={"goal": "找流動性好、綜合分數高的股票"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "queued" and body["source"] == "ai" and body["attempts"] == 1
    assert body["spec"]["sort_label"] == "多因子參考分" and len(body["spec"]["fingerprint"]) == 64
    assert body["user_id"] == str(ME) and body["result"] is None
    assert set(body) == {
        "id", "user_id", "created_at", "status", "source", "goal", "model", "attempts",
        "proposal", "errors", "spec", "result", "verdict", "error", "started_at",
        "finished_at", "tried_before",
    }  # fmt: skip
    import asyncio

    assert asyncio.run(run_next_strategy(client.repo)) is True
    done = client.get(f"{BASE}/runs/{body['id']}").json()
    assert done["status"] == "done" and done["result"]["curve"]["key"] == "strategy"
    assert done["verdict"]["level"] in {"pass", "weak", "fail", "insufficient"}
    listing = client.get(f"{BASE}/runs").json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == body["id"]
    assert listing["items"][0]["level"] == done["verdict"]["level"]


def test_a_rejected_proposal_comes_back_with_its_reasons(client) -> None:
    Setup.llm = FakeLLM({**GOOD_SPEC, "sort": "nope"})
    body = client.post(f"{BASE}/proposals", json={"goal": "高分股"}).json()
    assert body["status"] == "rejected" and body["attempts"] == 2 and body["errors"]
    assert body["spec"] is None and len(Setup.llm.calls) == 2


def test_refusals_before_the_model_use_no_quota(client, bare_client, monkeypatch) -> None:
    # no stored history: 409, the model is never called, no quota slot is used
    response = bare_client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert response.status_code == 409 and "歷史資料" in response.json()["detail"]
    assert Setup.llm.calls == [] and bare_client.repo.usage == {}
    assert bare_client.post(f"{BASE}/runs", json={"spec": GOOD_SPEC}).status_code == 409
    assert bare_client.get(f"{BASE}/meta").json()["panel"]["available"] is False
    # the model is not configured: 503
    monkeypatch.setattr(type(get_settings()), "llm_errors", lambda self: ["LLM_MODEL"])
    response = bare_client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert response.status_code == 503 and bare_client.repo.usage == {}
    assert bare_client.get(f"{BASE}/meta").json()["llm_enabled"] is False


def test_the_proposal_counts_against_the_daily_llm_quota(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "quota_llm_per_day", 1)
    assert client.post(f"{BASE}/proposals", json={"goal": "高分股"}).status_code == 200
    response = client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert response.status_code == 429 and "Retry-After" in response.headers
    # manual submissions never call the model and are not part of that quota
    assert client.post(f"{BASE}/runs", json={"spec": GOOD_SPEC}).status_code == 200


def test_a_model_failure_is_502_and_stores_nothing(client) -> None:
    Setup.llm = FakeLLM(LLMProviderError("upstream timeout"))
    response = client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert response.status_code == 502 and "upstream" in response.json()["detail"]
    assert client.repo.strategy_runs == {}


def test_a_transport_failure_does_not_show_the_model_servers_address(client) -> None:
    Setup.llm = FakeLLM(httpx.ConnectError("refused: http://10.0.0.5:8000/v1/chat/completions"))
    response = client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert response.status_code == 502
    assert response.json()["detail"] == "AI 暫時沒有回應，請稍後再試"


def test_validation_errors(client) -> None:
    assert client.post(f"{BASE}/proposals", json={"goal": ""}).status_code == 422
    assert client.post(f"{BASE}/proposals", json={"goal": "x" * 301}).status_code == 422
    assert client.post(f"{BASE}/proposals", json={"goal": " \n "}).status_code == 422
    response = client.post(f"{BASE}/runs", json={"spec": {**GOOD_SPEC, "top_n": 1, "x": 1}})
    assert response.status_code == 422 and len(response.json()["detail"]) == 2
    assert all(isinstance(item, str) for item in response.json()["detail"])
    assert client.repo.strategy_runs == {}
    assert client.get(f"{BASE}/runs?limit=0").status_code == 422
    assert client.get(f"{BASE}/runs?limit=51").status_code == 422
    assert client.get(f"{BASE}/runs?offset=-1").status_code == 422


def test_the_active_run_limit_is_429(client) -> None:
    for n in range(3):
        assert (
            client.post(f"{BASE}/runs", json={"spec": {**GOOD_SPEC, "top_n": 10 + n}}).status_code
            == 200
        )
    response = client.post(f"{BASE}/runs", json={"spec": {**GOOD_SPEC, "top_n": 40}})
    assert response.status_code == 429 and "3" in response.json()["detail"]
    proposal = client.post(f"{BASE}/proposals", json={"goal": "高分股"})
    assert proposal.status_code == 429 and Setup.llm.calls == []


def test_another_users_run_and_unknown_ids_are_404(client) -> None:
    mine = client.post(f"{BASE}/runs", json={"spec": GOOD_SPEC}).json()["id"]
    assert client.get(f"{BASE}/runs/{mine}").status_code == 200
    Who.principal = Principal("user", user=user(YOU))
    assert client.get(f"{BASE}/runs/{mine}").status_code == 404
    assert client.get(f"{BASE}/runs/{uuid4()}").status_code == 404
    assert client.get(f"{BASE}/runs").json() == {"items": [], "total": 0}
    assert client.get(f"{BASE}/runs/not-a-uuid").status_code == 422
