"""Paper performance report route: auth, ownership, window validation, empty account."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from paper_support import FRI, at, market_repo, quote

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import paper_trading
from quant_signal.domain.models import User
from quant_signal.infrastructure.memory import MemoryQuantRepository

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
async def repo() -> MemoryQuantRepository:
    repository = await market_repo()
    repository.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 9, 59))
    return repository


@pytest.fixture
def client(repo, monkeypatch):
    Who.principal = Principal("user", user=_user(ME))

    async def override():
        yield repo

    # Pin "now" to a Friday morning session so previews are deterministic.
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


def test_requires_a_signed_in_user(client) -> None:
    for principal in (Principal("anonymous"), Principal("api_key")):
        Who.principal = principal
        response = client.get(f"/api/v1/paper/accounts/{uuid4()}/performance")
        assert response.status_code == 403, principal.kind  # as every other paper route
        assert "登入" in response.json()["detail"]


def test_a_fresh_account_reports_empty_and_says_the_sample_is_thin(client) -> None:
    account = client.post("/api/v1/paper/accounts", json={"name": "主帳戶"}).json()
    response = client.get(f"/api/v1/paper/accounts/{account['id']}/performance?window=3m")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["window"] == "3m" and body["since"] == "2026-08-27"
    assert body["trades"]["count"] == 0 and body["trades"]["win_rate"] is None
    assert body["sample"]["enough_trades"] is False and body["sample"]["closed_trades"] == 0
    assert sum(b["count"] for b in body["histogram"]) == 0
    assert {i["code"] for i in body["insights"]} >= {"thin_trades"}


def test_another_user_gets_the_answer_for_a_missing_account(client) -> None:
    account = client.post("/api/v1/paper/accounts", json={"name": "主帳戶"}).json()
    mine = client.get(f"/api/v1/paper/accounts/{uuid4()}/performance")
    Who.principal = Principal("user", user=_user(YOU))
    theirs = client.get(f"/api/v1/paper/accounts/{account['id']}/performance")
    assert theirs.status_code == mine.status_code == 404
    assert theirs.json() == mine.json()


def test_an_unknown_window_is_refused(client) -> None:
    account = client.post("/api/v1/paper/accounts", json={"name": "主帳戶"}).json()
    response = client.get(f"/api/v1/paper/accounts/{account['id']}/performance?window=5y")
    assert response.status_code == 422
