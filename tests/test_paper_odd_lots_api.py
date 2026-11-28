"""Odd-lot (盤中零股) over REST: request validation, response shapes, /rules."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from paper_support import FRI, THU, at, market_repo, quote

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import paper_trading
from quant_signal.domain.models import User

ME = uuid4()
SYM = "1101.TW"
NOTE = "零股以整股成交價模擬撮合；實際零股行情可能略有不同。"


@pytest.fixture
def client(monkeypatch):
    repo = {}

    async def make():
        repo["r"] = await market_repo()
        repo["r"].quotes_latest[SYM] = quote(SYM, 100, at(FRI, 9, 59))

    import asyncio

    asyncio.run(make())

    async def override():
        yield repo["r"]

    real = paper_trading.PaperService.__init__

    def pinned(self, *args, **kwargs):
        kwargs.setdefault("clock", lambda: at(FRI, 10, 0))
        real(self, *args, **kwargs)

    monkeypatch.setattr(paper_trading.PaperService, "__init__", pinned)
    user = User(id=ME, google_sub="g", email="a@x.com", created_at=datetime.now(UTC))
    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[require_principal] = lambda: Principal("user", user=user)
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _account(client) -> str:
    response = client.post("/api/v1/paper/accounts", json={"name": "主帳戶"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _odd(**extra) -> dict:
    return {
        "symbol": SYM,
        "side": "buy",
        "order_type": "limit",
        "limit_price": 100,
        "unit": "odd",
        "shares": 10,
        **extra,
    }


def _board(**extra) -> dict:
    return {"symbol": SYM, "side": "buy", "order_type": "market", "lots": 1, **extra}


def test_odd_orders_are_validated_with_chinese_422s(client) -> None:
    acct = _account(client)
    url = f"/api/v1/paper/accounts/{acct}/orders"
    cases = [
        (_odd(shares=0), "零股股數必須介於 1 到 999 股之間"),
        (_odd(shares=1000), "零股股數必須介於 1 到 999 股之間"),
        (_odd(shares=None), "必須提供股數"),
        (_odd(shares="x"), "shares"),
        (_odd(lots=1), "零股委託不可帶張數"),
        (_odd(order_type="market", limit_price=None), "零股只能下限價單"),
        (_board(shares=10), "整張委託不可帶股數"),
        (_board(lots=0), "張數必須介於"),
        ({"symbol": SYM, "side": "buy", "order_type": "market"}, "請提供張數"),
        (_odd(unit="half"), "unit"),
    ]
    for body, needle in cases:
        for target in (url, url + "?preview=true"):
            response = client.post(target, json=body)
            assert response.status_code == 422, (body, response.text)
            assert needle in response.text, (body, response.text)
    assert client.post(url, json=_odd(lots=0)).status_code == 200  # zero lots is allowed


def test_preview_create_and_list_shapes(client) -> None:
    acct = _account(client)
    url = f"/api/v1/paper/accounts/{acct}/orders"
    preview = client.post(url + "?preview=true", json=_odd(shares=10)).json()
    assert preview["ok"] is True
    assert (preview["unit"], preview["lots"], preview["shares"]) == ("odd", 0, 10)
    assert preview["min_commission"] == 1 and preview["estimated_commission"] == 1
    assert preview["reserve"] == 1001 and preview["estimated_amount"] == 1000

    board_preview = client.post(url + "?preview=true", json=_board(lots=2)).json()
    assert (board_preview["unit"], board_preview["lots"], board_preview["shares"]) == (
        "lot",
        2,
        2000,
    )
    assert board_preview["min_commission"] == 20

    created = client.post(url, json=_odd(shares=10)).json()
    assert (created["unit"], created["lots"], created["shares"]) == ("odd", 0, 10)
    assert created["order_type"] == "limit" and created["status"] == "working"
    board = client.post(url, json=_board(lots=2)).json()
    assert (board["unit"], board["lots"], board["shares"]) == ("lot", 2, 2000)

    listed = client.get(url).json()["orders"]
    by_id = {o["id"]: o for o in listed}
    assert by_id[created["id"]]["unit"] == "odd" and by_id[created["id"]]["shares"] == 10
    assert by_id[board["id"]]["unit"] == "lot" and by_id[board["id"]]["shares"] == 2000
    cancelled = client.delete(f"{url}/{created['id']}").json()
    assert cancelled["unit"] == "odd" and cancelled["shares"] == 10


def test_existing_clients_keep_working(client) -> None:
    """A body without ``unit`` / ``shares`` is the board-lot body of before."""
    acct = _account(client)
    url = f"/api/v1/paper/accounts/{acct}/orders"
    old = client.post(
        url,
        json={"symbol": SYM, "side": "buy", "order_type": "limit", "limit_price": 100, "lots": 1},
    )
    assert old.status_code == 200 and old.json()["unit"] == "lot" and old.json()["shares"] == 1000


def test_account_positions_carry_the_split(client) -> None:
    acct = _account(client)
    repo = app.dependency_overrides[get_repository]
    store = {}

    async def grab():
        async for r in repo():
            store["r"] = r

    asyncio.run(grab())
    from uuid import UUID

    from test_paper_odd_lots import give

    async def book():
        await give(store["r"], UUID(acct), "buy", 1000, "100", at(THU, 10, 0))
        await give(store["r"], UUID(acct), "buy", 50, "100", at(THU, 10, 1))

    asyncio.run(book())
    position = client.get(f"/api/v1/paper/accounts/{acct}").json()["positions"][0]
    assert (position["shares"], position["lots"], position["odd_shares"]) == (1050, 1, 50)
    assert position["available_shares"] == 1050
    sell = client.post(
        f"/api/v1/paper/accounts/{acct}/orders",
        json=_odd(side="sell", shares=50),
    ).json()
    assert sell["status"] == "working" and sell["shares"] == 50
    after = client.get(f"/api/v1/paper/accounts/{acct}").json()["positions"][0]
    assert after["available_shares"] == 1000


def test_rules_carry_the_odd_lot_block(client) -> None:
    rules = client.get("/api/v1/paper/rules").json()
    assert rules["odd_lot"] == {
        "enabled": True,
        "min_shares": 1,
        "max_shares": 999,
        "min_commission": 1,
        "order_types": ["limit"],
        "note": NOTE,
    }
    assert rules["min_commission"] == 20 and rules["board_lot"] == 1000
    assert NOTE in "".join(rules["notes"])
