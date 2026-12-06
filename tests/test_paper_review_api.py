"""Holdings-review REST route: auth, ownership, contract shape, ``as_of``."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from paper_support import FRI, at, market_repo, quote
from test_paper_review import _buy

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import paper_trading
from quant_signal.domain.models import User

ME, YOU = uuid4(), uuid4()


def _user(user_id: UUID) -> User:
    return User(
        id=user_id,
        google_sub=f"g-{user_id}",
        email=f"{user_id}@x.com",
        created_at=datetime.now(UTC),
    )


class Who:
    principal: Principal = Principal("user", user=_user(ME))


@pytest.fixture
async def repo():
    repository = await market_repo()
    repository.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 9, 59))
    return repository


@pytest.fixture
def client(repo, monkeypatch):
    Who.principal = Principal("user", user=_user(ME))

    async def override():
        yield repo

    real = paper_trading.PaperService.__init__

    def pinned(self, *args, **kwargs):
        kwargs.setdefault("clock", lambda: at(FRI, 10, 0))
        real(self, *args, **kwargs)

    monkeypatch.setattr(paper_trading.PaperService, "__init__", pinned)
    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[require_principal] = lambda: Who.principal
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _account(client) -> str:
    response = client.post("/api/v1/paper/accounts", json={"name": "主帳戶"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_requires_a_signed_in_user(client) -> None:
    for principal in (Principal("anonymous"), Principal("api_key")):
        Who.principal = principal
        response = client.get(f"/api/v1/paper/accounts/{uuid4()}/review")
        assert response.status_code == 403, principal.kind


def test_other_users_and_unknown_accounts_are_404(client) -> None:
    account = _account(client)
    Who.principal = Principal("user", user=_user(YOU))
    assert client.get(f"/api/v1/paper/accounts/{account}/review").status_code == 404
    Who.principal = Principal("user", user=_user(ME))
    assert client.get(f"/api/v1/paper/accounts/{uuid4()}/review").status_code == 404


def test_bad_as_of_is_422(client) -> None:
    account = _account(client)
    assert client.get(f"/api/v1/paper/accounts/{account}/review?as_of=nope").status_code == 422


async def test_contract_shape_with_a_position(client, repo) -> None:
    account = _account(client)
    await _buy(repo, UUID(account), lots=1, day=at(FRI, 9).date())
    response = client.get(f"/api/v1/paper/accounts/{account}/review")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "account_id", "as_of", "requested_as_of", "equity", "cash", "summary", "positions",
        "thresholds", "notes",
    }  # fmt: skip
    assert set(body["summary"]) == {"positions", "action", "watch", "info", "quiet", "text"}
    (position,) = body["positions"]
    assert set(position) == {
        "symbol", "name", "shares", "lots", "odd_shares", "avg_cost", "close", "close_date",
        "market_value", "unrealized_pnl", "unrealized_pct", "weight_pct", "opened_on",
        "stop_loss", "take_profit", "stop_distance_pct", "target_distance_pct", "signal",
        "severity", "alerts", "link",
    }  # fmt: skip
    assert position["alerts"][0] == {
        "kind": "no_stop",
        "severity": "info",
        "message": "這筆持股沒有設定停損價。",
        "link": "/stock/1101.TW",
    }
    assert body["requested_as_of"] is None
    earlier = client.get(f"/api/v1/paper/accounts/{account}/review?as_of=2026-11-25")
    assert earlier.status_code == 422  # before the account's current epoch began
    assert "早於帳戶目前這一期的開始日" in earlier.json()["detail"]
    same_day = client.get(f"/api/v1/paper/accounts/{account}/review?as_of={at(FRI, 9).date()}")
    assert same_day.status_code == 200
