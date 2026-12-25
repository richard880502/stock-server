"""規則追蹤帳戶 over REST: everyone signed in reads them, nobody changes them, and the public
summary (``GET /api/v1/playbook/paper``). In memory, fixed clock, no network, no model."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from paper_support import FRI, MON, at
from test_playbook_paper import CHEAP, DEAR, MID, RULEBOOK, World, world

from quant_signal.adapters.rest import paper as paper_routes
from quant_signal.adapters.rest import paper_proposals as proposal_routes
from quant_signal.adapters.rest import playbook as playbook_routes
from quant_signal.adapters.rest import security
from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import paper_trading
from quant_signal.domain.models import User
from quant_signal.settings import Settings

PAPER = "/api/v1/paper"
SUMMARY = "/api/v1/playbook/paper"
DETAIL = "規則追蹤帳戶只能查看"
ME, YOU = uuid4(), uuid4()


def _user(user_id) -> Principal:
    return Principal(
        "user",
        user=User(
            id=user_id,
            google_sub=f"g-{user_id}",
            email=f"{user_id}@x.com",
            created_at=datetime.now(UTC),
        ),
    )


class Who:
    principal = _user(ME)


async def _traded() -> World:
    """Both accounts hold what was signalled on THU and filled on FRI; DEAR was skipped."""
    w = await world()
    await w.trade(CHEAP)
    await w.trade(DEAR)
    await w.trade(MID, book="blocked")
    await w.run()
    await w.session(FRI, {CHEAP: 20.0, MID: 100.0})
    return w


@pytest.fixture
def state() -> World:
    return asyncio.run(_traded())


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, llm_api_key="test", llm_model="test")


@pytest.fixture
def client(state, settings, monkeypatch):
    playbook_routes.clear_paper_cache()
    Who.principal = _user(ME)

    async def override():
        yield state.repo

    real = paper_trading.PaperService.__init__

    def pinned(self, *args, **kwargs):
        if kwargs.get("clock") is None:
            kwargs["clock"] = lambda: at(MON, 20)
        real(self, *args, **kwargs)

    monkeypatch.setattr(paper_trading.PaperService, "__init__", pinned)
    for module in (paper_routes, proposal_routes, playbook_routes):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[security._get_repository] = override
    app.dependency_overrides[require_principal] = lambda: Who.principal
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    playbook_routes.clear_paper_cache()


def _site(client) -> list[dict]:
    listed = client.get(f"{PAPER}/accounts").json()["accounts"]
    return [a for a in listed if a["read_only"]]


def _mine(client, name="主帳戶") -> dict:
    response = client.post(f"{PAPER}/accounts", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def _routes() -> set[tuple[str, str]]:
    return {
        (method, path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(f"{PAPER}/")
        for method in operations
    }


# --- listing --------------------------------------------------------------------------


def test_the_site_accounts_come_after_ones_own_and_do_not_count(client) -> None:
    listed = client.get(f"{PAPER}/accounts").json()
    assert [a["follow"]["mode"] for a in listed["accounts"]] == ["rule", "ignore_gate"]
    names = ["a", "b", "c"]
    for name in names:
        created = _mine(client, name)
        assert created["follow"] is None and created["read_only"] is False
    listed = client.get(f"{PAPER}/accounts").json()
    assert sorted(a["name"] for a in listed["accounts"][:3]) == names
    assert [a["follow"]["label"] for a in listed["accounts"][3:]] == [
        "照大盤規則",
        "不看大盤（對照）",
    ]
    assert listed["accounts"][3]["follow"]["rulebook_id"] == RULEBOOK.id
    assert listed["max_accounts"] == 3
    assert client.post(f"{PAPER}/accounts", json={"name": "d"}).status_code == 409


def test_a_user_may_reuse_a_site_accounts_name(client) -> None:
    name = _site(client)[0]["name"]
    created = _mine(client, name)
    assert created["read_only"] is False and created["follow"] is None
    other = _mine(client, "其他")
    patched = client.patch(f"{PAPER}/accounts/{other['id']}", json={"name": "新名字"})
    assert patched.status_code == 200, patched.text
    assert [a["name"] for a in _site(client)][0] == name


def test_switched_off_they_are_neither_listed_nor_readable(client, settings) -> None:
    account_id = _site(client)[0]["id"]
    settings.playbook_paper_enabled = False
    assert client.get(f"{PAPER}/accounts").json()["accounts"] == []
    assert client.get(f"{PAPER}/accounts/{account_id}").status_code == 404
    assert client.delete(f"{PAPER}/accounts/{account_id}").status_code == 404
    body = client.get(SUMMARY).json()
    assert body["enabled"] is False and body["accounts"] == []


# --- reading and writing ---------------------------------------------------------------


@pytest.mark.parametrize("who", [ME, YOU])
def test_every_signed_in_user_reads_every_get(client, who) -> None:
    Who.principal = _user(who)
    account = _site(client)[0]
    reads = sorted(path for method, path in _routes() if method == "get" and "{account_id}" in path)
    assert len(reads) >= 10
    for template in reads:
        path = template.replace("{account_id}", account["id"])
        if "{proposal_id}" in path:
            # Nobody can make a proposal for a site account, so there is none to read.
            response = client.get(path.replace("{proposal_id}", str(uuid4())))
            assert response.status_code == 404 and "提案" in response.json()["detail"]
            continue
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
    base = f"{PAPER}/accounts/{account['id']}"
    detail = client.get(base).json()
    assert detail["read_only"] is True and detail["follow"]["mode"] == "rule"
    assert [p["symbol"] for p in detail["positions"]] == [CHEAP]
    orders = client.get(f"{base}/orders").json()["orders"]
    assert orders and {o["source"] for o in orders} == {"playbook"}


def test_every_write_is_refused(client, state) -> None:
    account_id = _site(client)[0]["id"]
    order = {"symbol": CHEAP, "side": "buy", "order_type": "market", "lots": 1}
    bodies: dict[tuple[str, str], list[tuple[str, dict | None]]] = {
        ("patch", "/accounts/{account_id}"): [("", {"name": "mine now"})],
        ("delete", "/accounts/{account_id}"): [("", None)],
        ("post", "/accounts/{account_id}/reset"): [("", None)],
        ("post", "/accounts/{account_id}/orders"): [("", order), ("?preview=true", order)],
        ("delete", "/accounts/{account_id}/orders/{order_id}"): [("", None)],
        ("post", "/accounts/{account_id}/transfers"): [
            ("", {"direction": "out", "amount": 1000, "request_id": str(uuid4())})
        ],
        ("post", "/accounts/{account_id}/proposals"): [("", {"symbol": CHEAP})],
        ("post", "/accounts/{account_id}/proposals/{proposal_id}/reject"): [("", {})],
    }
    writes = {
        (method, path.removeprefix(PAPER)) for method, path in _routes() if method != "get"
    }
    # A new write route has to be added here, and so be shown to refuse. Creating one's own
    # account is the only write that names no account.
    assert writes == {*bodies, ("post", "/accounts")}

    before = asyncio.run(state.repo.get_paper_account(UUID(account_id)))
    orders_before = asyncio.run(state.orders())
    for (method, template), cases in bodies.items():
        for query, body in cases:
            path = template.replace("{account_id}", account_id)
            path = path.replace("{order_id}", str(orders_before[0].id))
            path = path.replace("{proposal_id}", str(uuid4()))
            response = client.request(method.upper(), PAPER + path + query, json=body)
            assert response.status_code == 403, (method, template, query, response.text)
            assert response.json()["detail"] == DETAIL, (method, template)
    assert asyncio.run(state.repo.get_paper_account(UUID(account_id))) == before
    assert asyncio.run(state.orders()) == orders_before
    assert not state.repo.usage  # a refused proposal costs no quota


def test_another_users_account_stays_private(client) -> None:
    Who.principal = _user(YOU)
    theirs = _mine(client, "別人的")
    Who.principal = _user(ME)
    base = f"{PAPER}/accounts/{theirs['id']}"
    for suffix in ("", "/orders", "/fills", "/equity", "/transfers", "/performance", "/review"):
        assert client.get(base + suffix).status_code == 404, suffix
    assert client.delete(base).status_code == 404
    assert client.get(f"{base}/proposals").status_code == 404
    assert theirs["id"] not in [a["id"] for a in client.get(f"{PAPER}/accounts").json()["accounts"]]


def test_site_accounts_still_need_a_signed_in_user(client) -> None:
    account_id = _site(client)[0]["id"]
    for principal in (Principal("anonymous"), Principal("api_key")):
        Who.principal = principal
        assert client.get(f"{PAPER}/accounts/{account_id}").status_code == 403


# --- the public summary ----------------------------------------------------------------


def test_the_summary_with_fills(client) -> None:
    Who.principal = Principal("anonymous")
    body = client.get(SUMMARY).json()
    assert (body["enabled"], body["slot_pct"], body["initial_cash"]) == (True, 2.25, 1_000_000)
    assert body["notes"] and "2.25%" in body["notes"][0]
    rule, other = body["accounts"]
    assert (rule["mode"], rule["label"]) == ("rule", "照大盤規則")
    assert (other["mode"], other["label"]) == ("ignore_gate", "不看大盤（對照）")
    assert rule["name"] == "規則追蹤｜照大盤規則" and rule["started_at"] == "2026-11-26"
    # CHEAP is a board lot and 250 odd shares; DEAR costs more than one slot.
    assert (rule["buys_filled"], other["buys_filled"], rule["sells_filled"]) == (2, 3, 0)
    assert (rule["positions"], other["positions"], rule["working_orders"]) == (1, 2, 0)
    assert rule["skipped"] == {"price_above_slot": 1}
    assert rule["last_fill_at"].startswith("2026-11-27")
    assert 0 < rule["cash"] < rule["equity"]
    assert rule["cash_pct"] == round(rule["cash"] / rule["equity"] * 100, 2)
    assert rule["total_return_pct"] == round((rule["equity"] / 1_000_000 - 1) * 100, 2)
    assert rule["benchmark_return_pct"] is None  # no TAIEX rows stored


def test_the_summary_is_worked_out_once_a_minute(client, state, monkeypatch) -> None:
    real, calls = state.repo.list_paper_fills, []

    async def counted(*args, **kwargs):
        calls.append(args)
        return await real(*args, **kwargs)

    monkeypatch.setattr(state.repo, "list_paper_fills", counted)
    first = client.get(SUMMARY).json()
    assert calls
    calls.clear()
    assert client.get(SUMMARY).json() == first and not calls


def test_the_summary_is_off_without_paper_trading(client, settings) -> None:
    settings.paper_trading_enabled = False
    body = client.get(SUMMARY).json()
    assert body["enabled"] is False and body["accounts"] == []


def test_the_notes_do_not_promise_the_same_exits(client) -> None:
    notes = "".join(client.get(SUMMARY).json()["notes"])
    assert "賣出時點可能不同" in notes and "賣出時點相同" not in notes


def test_the_summary_before_the_first_run(client, state) -> None:
    state.repo.paper.accounts.clear()
    body = client.get(SUMMARY).json()
    assert body["enabled"] is True and body["accounts"] == []
