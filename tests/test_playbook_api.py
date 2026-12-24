"""The playbook's REST routes and MCP tools over the in-memory store: no model calls outside
the debate, holdings private to their owner, cost prices kept out of everything shared, and
the debate's switch and quota."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from types import ModuleType
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_playbook_service import FRIDAY, A, B, World, at

from quant_signal.adapters.rest import main as rest_main
from quant_signal.adapters.rest import playbook as rest_playbook
from quant_signal.adapters.rest import security
from quant_signal.application import llm_analysis, playbook
from quant_signal.application.playbook_ports import DebateLimitReached, DebateUnavailable
from quant_signal.application.user_auth import (
    SESSION_COOKIE,
    new_session_token,
    quota_day,
    utcnow,
)
from quant_signal.domain.playbook import DISCLAIMER, PlaybookDebate
from quant_signal.settings import Settings

BASE = "/api/v1/playbook"
COST = 87.6543


class NoModel:
    def __init__(self, *args, **kwargs) -> None:
        raise AssertionError("the playbook must not call a model")


def _settings(**overrides) -> Settings:
    values = {"api_auth_enabled": True, "quota_llm_per_day": 2, **overrides}
    return Settings(_env_file=None, **values)


@pytest.fixture
def world(monkeypatch):
    world = World()

    async def prepare():
        await world.fill()
        await world.service.build_day(at(FRIDAY, 23))

    asyncio.run(prepare())
    monkeypatch.setattr(playbook, "packaged_rulebooks", lambda: (world.book,))
    monkeypatch.setitem(
        playbook.PlaybookService.__init__.__kwdefaults__, "clock", lambda: at(FRIDAY, 23)
    )
    for module in (rest_main, llm_analysis):
        monkeypatch.setattr(module, "create_llm_client", NoModel)
        monkeypatch.setattr(module, "create_judge_llm_client", NoModel)
    return world


@pytest.fixture
def client(world, monkeypatch):
    repo = world.repo

    async def override():
        yield repo

    app = rest_main.app
    app.dependency_overrides[rest_main.get_repository] = override
    app.dependency_overrides[security._get_repository] = override
    settings = _settings()
    for module in (rest_main, security, rest_playbook):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    with TestClient(app) as c:
        c.repo, c.settings = repo, settings  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()


def _sign_in(client, email: str):
    async def create():
        user = await client.repo.upsert_google_user(
            google_sub=email, email=email, name=email, picture=None
        )
        token, hashed = new_session_token()
        await client.repo.create_user_session(
            user_id=user.id, token_hash=hashed, expires_at=utcnow() + timedelta(days=1)
        )
        return user, token

    user, token = asyncio.run(create())
    client.cookies.set(SESSION_COOKIE, token)
    return user


def _api_key(client) -> dict:
    from quant_signal.application.auth import ApiKeyService

    raw, _ = asyncio.run(ApiKeyService(client.repo).create("ci"))
    return {"Authorization": f"Bearer {raw}"}


def _hold(client, symbol=A, **body):
    body = {"entry_date": "2026-12-14", "cost_price": COST, **body}
    return client.put(f"{BASE}/holdings/{symbol}", json=body)


# --------------------------------------------------------------------------- reading


def test_every_read_answers_with_a_disclaimer_and_calls_no_model(client) -> None:
    _sign_in(client, "a@x.com")
    assert _hold(client).status_code == 200
    for path in ("/today", f"/stocks/{A}", "/rules", "/record", "/holdings"):
        response = client.get(BASE + path)
        assert response.status_code == 200, path
        assert response.json()["disclaimer"] == DISCLAIMER, path
    assert _hold(client).json()["disclaimer"] == DISCLAIMER
    assert client.get(f"{BASE}/today").json()["lists"][0]["entries"]
    assert client.delete(f"{BASE}/holdings/{A}").status_code == 204


def test_unknown_stock_is_404_and_bad_record_arguments_are_refused(client) -> None:
    _sign_in(client, "a@x.com")
    assert client.get(f"{BASE}/stocks/0000.TW").status_code == 404
    assert _hold(client, "0000.TW").status_code == 404
    assert client.get(f"{BASE}/record", params={"limit": 201}).status_code == 422
    assert client.get(f"{BASE}/record", params={"book": "paper"}).status_code == 422
    for name in ("version", "offset"):  # beyond a Postgres integer: refused, not a 500
        assert client.get(f"{BASE}/record", params={name: 2**31}).status_code == 422
    assert client.get(f"{BASE}/record", params={"symbol": "0000"}).json()["total"] == 0


def test_today_before_the_first_day_says_so(client) -> None:
    client.repo.playbook_days.clear()
    _sign_in(client, "a@x.com")
    body = client.get(f"{BASE}/today").json()
    assert body["as_of"] is None and body["data_note"] == "第一次計算中"
    assert body["disclaimer"] == DISCLAIMER


def test_switching_the_playbook_off_closes_every_route(client) -> None:
    _sign_in(client, "a@x.com")
    client.settings.playbook_enabled = False
    for path in ("/today", f"/stocks/{A}", "/rules", "/record", "/holdings"):
        assert client.get(BASE + path).status_code == 503, path


# --------------------------------------------------------------------------- holdings


def test_holdings_need_a_signed_in_person(client) -> None:
    assert client.get(f"{BASE}/holdings").status_code == 401
    assert _hold(client).status_code == 401
    headers = _api_key(client)
    assert client.get(f"{BASE}/holdings", headers=headers).status_code == 403
    assert client.delete(f"{BASE}/holdings/{A}", headers=headers).status_code == 403


def test_one_user_never_sees_or_removes_anothers_holding(client) -> None:
    _sign_in(client, "a@x.com")
    saved = _hold(client, "1111")
    assert saved.status_code == 200 and saved.json()["symbol"] == A
    assert saved.json()["holding"]["cost_price"] == COST
    assert client.get(f"{BASE}/stocks/{A}").json()["holding"] is not None

    _sign_in(client, "b@x.com")
    assert client.get(f"{BASE}/holdings").json()["items"] == []
    assert client.get(f"{BASE}/stocks/{A}").json()["holding"] is None
    assert client.delete(f"{BASE}/holdings/{A}").status_code == 204
    assert [h.symbol for h in client.repo.playbook_holdings.values()] == [A]


def test_holding_input_is_checked(client) -> None:
    _sign_in(client, "a@x.com")
    assert _hold(client, entry_date="2999-01-01").status_code == 422
    assert _hold(client, cost_price=0).status_code == 422
    assert client.put(f"{BASE}/holdings/{A}", json={"cost_price": 1}).status_code == 422
    assert client.repo.playbook_holdings == {}


def test_the_number_of_holdings_is_limited(client) -> None:
    _sign_in(client, "a@x.com")
    client.settings.playbook_max_holdings = 1
    assert _hold(client, A).status_code == 200
    refused = _hold(client, "2222.TW")
    assert refused.status_code == 409 and "最多標記 1 檔" in refused.json()["detail"]
    assert _hold(client, A, cost_price=1).status_code == 200  # changing one is no new one


def test_the_cost_price_stays_out_of_logs_and_shared_answers(client, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    _sign_in(client, "a@x.com")
    _hold(client)
    client.get(f"{BASE}/holdings")
    client.get(f"{BASE}/stocks/{A}")
    shared = [client.get(f"{BASE}{path}").text for path in ("/today", "/record", "/rules")]
    assert str(COST) not in "".join(shared)
    assert str(COST) not in caplog.text


# --------------------------------------------------------------------------- the debate


def _debate(status="running") -> PlaybookDebate:
    return PlaybookDebate(
        id=uuid4(),
        symbol=A,
        as_of=FRIDAY,
        status=status,
        stage="done" if status == "done" else "arguing",
        model="fake",
        prompt_version="1",
        started_at=at(FRIDAY, 21),
    )


class FakeDebates:
    """Follows the ``DebateService`` contract: charges only when it starts a run."""

    def __init__(self) -> None:
        self.stored: dict[str, PlaybookDebate] = {}
        self.fail: Exception | None = None
        self.refunds = []

    async def latest(self, repository, symbol):
        return self.stored.get(symbol)

    async def start(self, repository, symbol, *, charge, refund):
        if symbol in self.stored:
            return self.stored[symbol]
        await charge()
        if self.fail is not None:
            raise self.fail
        self.refunds.append(refund)
        self.stored[symbol] = _debate()
        return self.stored[symbol]


@pytest.fixture
def debates(client, monkeypatch):
    service = FakeDebates()
    module = ModuleType(rest_playbook.DEBATE_MODULE)
    module.create_debate_service = lambda: service
    monkeypatch.setitem(sys.modules, rest_playbook.DEBATE_MODULE, module)
    client.settings.playbook_debate_enabled = True
    client.settings.llm_enabled = True
    monkeypatch.setattr(Settings, "llm_errors", lambda self: [])
    return service


def _used(client, user) -> int:
    return client.repo.usage.get((user.id, "llm", quota_day(utcnow())), 0)


def test_without_the_module_the_server_starts_and_the_debate_is_closed(
    client, monkeypatch
) -> None:
    monkeypatch.setitem(sys.modules, rest_playbook.DEBATE_MODULE, None)
    _sign_in(client, "a@x.com")
    assert rest_main.create_app()
    for enabled in (False, True):
        client.settings.playbook_debate_enabled = enabled
        for method in (client.get, client.post):
            response = method(f"{BASE}/stocks/{A}/debate")
            assert response.status_code == 503
            assert response.json()["detail"] == "辯論功能尚未開放"
    assert client.get(f"{BASE}/today").status_code == 200


def test_a_run_is_charged_once_and_a_stored_result_is_free(client, debates) -> None:
    user = _sign_in(client, "a@x.com")
    url = f"{BASE}/stocks/{A}/debate"
    assert client.get(url).status_code == 404 and _used(client, user) == 0

    started = client.post(url)
    assert started.status_code == 202 and started.json()["disclaimer"] == DISCLAIMER
    assert client.post(url).status_code == 202 and _used(client, user) == 1

    debates.stored[A] = _debate("done")
    assert client.post(url).status_code == 200
    assert client.get(url).json()["disclaimer"] == DISCLAIMER
    assert _used(client, user) == 1


def test_a_failed_background_run_gives_the_use_back_once(client, debates) -> None:
    user = _sign_in(client, "a@x.com")
    client.post(f"{BASE}/stocks/{A}/debate")
    assert _used(client, user) == 1

    async def fail_twice():
        await debates.refunds[0]()
        await debates.refunds[0]()

    client.repo.usage[(user.id, "llm", quota_day(utcnow()))] = 2  # another use in between
    asyncio.run(fail_twice())
    assert _used(client, user) == 1


@pytest.mark.parametrize(
    ("error", "status"), [(DebateUnavailable("資料不足"), 409), (RuntimeError("boom"), None)]
)
def test_a_failed_start_is_refunded(client, debates, error, status) -> None:
    user = _sign_in(client, "a@x.com")
    debates.fail = error
    url = f"{BASE}/stocks/{B}/debate"
    if status is None:
        with pytest.raises(RuntimeError):
            client.post(url)
    else:
        assert client.post(url).status_code == status
    assert _used(client, user) == 0


def test_a_failed_refund_can_be_tried_again_but_not_twice(client, debates, monkeypatch) -> None:
    user = _sign_in(client, "a@x.com")
    client.post(f"{BASE}/stocks/{A}/debate")
    client.repo.usage[(user.id, "llm", quota_day(utcnow()))] = 2  # another use in between
    real, errors = client.repo.refund_usage, [OSError("the database went away")]

    async def flaky(*args):
        if errors:
            raise errors.pop()
        return await real(*args)

    monkeypatch.setattr(client.repo, "refund_usage", flaky)
    refund = debates.refunds[0]

    async def three_times():
        with pytest.raises(OSError):
            await refund()
        await refund()
        await refund()

    asyncio.run(three_times())
    assert _used(client, user) == 1


def test_used_up_quota_and_a_missing_model_start_nothing(client, debates, monkeypatch) -> None:
    user = _sign_in(client, "a@x.com")
    client.repo.usage[(user.id, "llm", quota_day(utcnow()))] = 2
    blocked = client.post(f"{BASE}/stocks/{A}/debate")
    assert blocked.status_code == 429 and "2 次" in blocked.json()["detail"]
    assert int(blocked.headers["retry-after"]) > 0

    monkeypatch.setattr(Settings, "llm_errors", lambda self: ["LLM_MODEL"])
    assert client.post(f"{BASE}/stocks/{A}/debate").status_code == 503
    assert debates.stored == {} and _used(client, user) == 2


def test_the_sites_daily_cap_is_a_429_without_a_charge(client, debates) -> None:
    user = _sign_in(client, "a@x.com")
    debates.fail = DebateLimitReached("今天全站的辯論次數已達上限，明天再試。")
    refused = client.post(f"{BASE}/stocks/{B}/debate")
    assert refused.status_code == 429
    assert refused.json()["detail"] == "今天全站的辯論次數已達上限，明天再試。"
    assert int(refused.headers["retry-after"]) > 0
    assert _used(client, user) == 0


@pytest.fixture
def real_debates(client, monkeypatch):
    """The real debate service over the test's store, with a model that never answers."""
    from quant_signal.application import playbook_debate

    class Hanging:
        model_name = "hanging"

        async def complete_json(self, system_prompt, payload):
            await asyncio.Event().wait()

    @asynccontextmanager
    async def scope():
        yield client.repo

    real = playbook_debate.create_debate_service
    monkeypatch.setattr(
        playbook_debate,
        "create_debate_service",
        lambda: real(settings=client.settings, client=Hanging(), repository_scope=scope),
    )
    client.settings.playbook_debate_enabled = True
    monkeypatch.setattr(Settings, "llm_errors", lambda self: [])
    return playbook_debate


def test_the_cap_of_the_real_service_charges_nobody(client, real_debates) -> None:
    client.settings.playbook_debate_daily_cap = 0
    user = _sign_in(client, "a@x.com")
    refused = client.post(f"{BASE}/stocks/{A}/debate")
    assert (refused.status_code, refused.json()["detail"]) == (
        429,
        "今天全站的辯論次數已達上限，明天再試。",
    )
    assert _used(client, user) == 0
    assert client.get(f"{BASE}/stocks/{A}/debate").status_code == 404


def test_shutting_the_server_down_stores_the_failure_and_refunds(client, real_debates) -> None:
    app = rest_main.app
    user = _sign_in(client, "a@x.com")
    with TestClient(app, cookies=client.cookies) as server:
        assert server.post(f"{BASE}/stocks/{A}/debate").status_code == 202
        assert _used(client, user) == 1
    assert _used(client, user) == 0
    (row,) = client.repo.playbook_debates.values()
    assert (row.status, row.error) == ("failed", real_debates.ERROR_STOPPED)
    shown = client.get(f"{BASE}/stocks/{A}/debate").json()
    assert shown["status"] == "failed" and "不扣額度" in shown["error"]


# --------------------------------------------------------------------------- MCP


async def test_mcp_tools_read_the_playbook_without_a_model(world, monkeypatch) -> None:
    from quant_signal.adapters.mcp import server

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(server, "session_factory", session)
    monkeypatch.setattr(server, "PostgresQuantRepository", lambda _session: world.repo)
    monkeypatch.setattr(server, "create_llm_client", NoModel)

    today = await server.get_playbook_today()
    verdict = await server.get_playbook_stock("1111")
    assert today["disclaimer"] == verdict["disclaimer"] == DISCLAIMER
    assert verdict["symbol"] == A and verdict["holding"] is None

    names = {tool.name for tool in await server.mcp.list_tools()}
    assert {"get_playbook_today", "get_playbook_stock", "generate_debate_analysis"} <= names

    monkeypatch.setattr(server.settings, "playbook_enabled", False)
    with pytest.raises(ValueError):
        await server.get_playbook_today()
