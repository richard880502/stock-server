"""The AI scorecard API and the recording hooks on the advice routes (fake model, memory repo)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from paper_proposal_support import real_context
from paper_support import THU, market_repo

from quant_signal.adapters.rest import main as rest_main
from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, _get_repository, require_principal
from quant_signal.application import advice_review
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.llm_analysis import (
    DEBATE_PROMPT_VERSION,
    PROMPT_VERSION,
    STREAM_GUIDANCE_PROMPT_VERSION,
    AnalysisContextService,
)
from quant_signal.domain.advice import ABANDON_AFTER_DAYS, AdviceOutcome, AdviceRecord
from quant_signal.domain.models import User
from quant_signal.settings import get_settings

ME = uuid4()
SYMBOL = "1101.TW"


def _user(user_id: UUID) -> User:
    return User(
        id=user_id,
        google_sub=f"g-{user_id}",
        email=f"{user_id}@x.com",
        created_at=datetime.now(UTC),
    )


class Fake:
    """Canned model answers; the stream ends with a stance line."""

    model_name = "fake-model"
    stream_tokens = ["先看量能，", "條件成立再分批。\n", "立場：偏多"]

    async def complete_json(self, system_prompt: str, payload: dict) -> dict:
        if "多方（看漲）" in system_prompt:
            return {"stance": "bullish", "thesis": "多", "key_evidence": ["e"]}
        if "空方（看跌）" in system_prompt:
            return {"stance": "bearish", "thesis": "空", "key_evidence": ["e"]}
        if "裁決者" not in system_prompt and "風險管理研究員" in system_prompt:
            return {"summary": "風險", "risk_warnings": [], "invalidation_conditions": []}
        return {
            "headline": "多方較強",
            "stance": "bullish",
            "operation_guide": "分批試單。",
            "key_evidence": ["訊號偏多"],
        }

    async def stream_text(self, system_prompt: str, payload: dict):
        for token in self.stream_tokens:
            yield token


class Who:
    principal = Principal("user", user=_user(ME))


@pytest.fixture
async def repo():
    return await market_repo()


@pytest.fixture
async def client(repo, monkeypatch):
    Who.principal = Principal("user", user=_user(ME))
    context = await real_context(repo)

    async def override():
        yield repo

    async def build(self, **kwargs):
        return context

    monkeypatch.setattr(AnalysisContextService, "build", build)
    monkeypatch.setattr(type(get_settings()), "llm_errors", lambda self: [])
    monkeypatch.setattr(rest_main, "create_llm_client", lambda _settings: Fake())
    monkeypatch.setattr(rest_main, "create_judge_llm_client", lambda _settings: None)
    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[_get_repository] = override
    app.dependency_overrides[require_principal] = lambda: Who.principal
    with TestClient(app) as c:
        c.repo = repo
        yield c
    app.dependency_overrides.clear()


def _body(as_of: date = THU) -> dict[str, Any]:
    return {"symbol": SYMBOL, "as_of": as_of.isoformat()}


def _records(repo) -> list[AdviceRecord]:
    return list(repo.advice_records.values())


# --- hooks -----------------------------------------------------------------------


def test_llm_analysis_is_recorded_and_the_response_is_unchanged(client) -> None:
    response = client.post("/api/v1/llm-analyses", json=_body())

    assert response.status_code == 200, response.text
    assert set(response.json()) == {
        "symbol", "as_of", "model", "prompt_version", "generated_at", "judgement", "context",
    }  # fmt: skip
    (record,) = _records(client.repo)
    assert record.kind == "guide" and record.prompt_version == PROMPT_VERSION
    assert record.stance == "bullish" and record.channel == "web"
    assert record.user_id == ME and record.as_of == THU
    assert record.evidence is not None and "symbol_signal" in record.evidence


def test_debate_is_recorded(client) -> None:
    response = client.post("/api/v1/debate-analyses", json=_body())

    assert response.status_code == 200, response.text
    (record,) = _records(client.repo)
    assert record.kind == "debate" and record.prompt_version == DEBATE_PROMPT_VERSION
    assert record.judge_model == "fake-model" and record.stance == "bullish"
    assert record.evidence is not None and "evidence" in record.evidence


def _events(response) -> list[tuple[str, dict]]:
    events = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def test_stream_is_recorded_before_done_and_keeps_the_stance_line_visible(client) -> None:
    response = client.post("/api/v1/llm-analyses/stream", json=_body())

    events = _events(response)
    assert [name for name, _ in events] == ["meta", "delta", "delta", "delta", "done"]
    shown = "".join(data["text"] for name, data in events if name == "delta")
    assert shown.endswith("立場：偏多")  # the line stays visible to the reader
    (record,) = _records(client.repo)
    assert events[-1][1] == {"advice_id": str(record.id)}
    assert record.prompt_version == STREAM_GUIDANCE_PROMPT_VERSION
    assert record.stance == "bullish"
    assert record.text == "先看量能，條件成立再分批。"
    assert record.headline == "先看量能，條件成立再分批。"
    assert record.user_id == ME


def test_stream_without_a_stance_line_records_no_stance(client, monkeypatch) -> None:
    monkeypatch.setattr(Fake, "stream_tokens", ["只有一段話"])

    events = _events(client.post("/api/v1/llm-analyses/stream", json=_body()))

    assert events[-1][0] == "done" and "advice_id" in events[-1][1]
    (record,) = _records(client.repo)
    assert record.stance is None and record.text == "只有一段話"


def test_api_key_and_anonymous_callers_record_without_a_user(client) -> None:
    for principal in (Principal("api_key"), Principal("anonymous")):
        Who.principal = principal
        assert client.post("/api/v1/llm-analyses", json=_body()).status_code == 200

    records = _records(client.repo)
    assert len(records) == 2 and all(record.user_id is None for record in records)


def test_a_backdated_request_is_flagged(client) -> None:
    client.post("/api/v1/llm-analyses", json=_body(date(2026, 11, 24)))

    (record,) = _records(client.repo)
    assert record.backdated is True


def test_a_failing_advice_store_does_not_break_any_route(client) -> None:
    async def broken(record):
        raise RuntimeError("storage down")

    client.repo.save_advice = broken

    assert client.post("/api/v1/llm-analyses", json=_body()).status_code == 200
    assert client.post("/api/v1/debate-analyses", json=_body()).status_code == 200
    events = _events(client.post("/api/v1/llm-analyses/stream", json=_body()))
    assert events[-1] == ("done", {})
    assert _records(client.repo) == []


# --- the review API ----------------------------------------------------------------


def _advice(days_ago: int = 10, **overrides: Any) -> AdviceRecord:
    base: dict[str, Any] = {
        "id": uuid4(),
        "user_id": ME,
        "kind": "guide",
        "symbol": "2330",
        "name": "台積電",
        "as_of": datetime.now(TAIPEI).date() - timedelta(days=days_ago),
        "created_at": datetime.now(UTC) - timedelta(days=days_ago),
        "model": "m",
        "prompt_version": "v1",
        "stance": "bullish",
        "headline": "看多",
        "text": "理由",
        "signal_action": "increase",
        "signal_score": 70.0,
        "regime": "risk_on",
        "evidence": {"symbol_signal": {"score": 70}},
        "evidence_bytes": 30,
    }
    base.update(overrides)
    return AdviceRecord(**base)


def _outcome(advice: AdviceRecord, horizon: int = 20, **overrides: Any) -> AdviceOutcome:
    base: dict[str, Any] = {
        "advice_id": advice.id,
        "horizon": horizon,
        "final": True,
        "sessions": horizon,
        "entry_date": advice.as_of,
        "entry_close": 100.0,
        "last_date": advice.as_of + timedelta(days=30),
        "last_close": 105.0,
        "return_pct": 5.0,
        "benchmark_return_pct": 3.0,
        "excess_pct": 2.0,
        "max_gain_pct": 6.0,
        "max_drawdown_pct": -1.0,
        "evaluated_at": datetime.now(UTC),
    }
    base.update(overrides)
    return AdviceOutcome(**base)


async def _seed(repo) -> dict[str, AdviceRecord]:
    win = _advice(symbol="2330")
    loss = _advice(
        kind="debate", symbol="2317", stance="bearish", signal_action="reduce", regime="neutral",
        prompt_version="d1",
    )  # fmt: skip
    old_version_of_win = _advice(
        symbol="2330", as_of=win.as_of, created_at=win.created_at - timedelta(hours=1)
    )
    backdated = _advice(symbol="1101", backdated=True)
    pending = _advice(kind="proposal", symbol="2412", prompt_version="p1", stop_loss=95.0)
    split = _advice(symbol="2603")
    ancient = _advice(days_ago=400, symbol="9999")
    records = [win, loss, old_version_of_win, backdated, pending, split, ancient]
    for record in records:
        await repo.save_advice(record)
    await repo.upsert_advice_outcomes(
        [
            _outcome(win),
            _outcome(win, 5, return_pct=1.0, excess_pct=0.5),
            _outcome(loss, return_pct=3.0, excess_pct=0.0),
            _outcome(backdated),
            _outcome(split, corporate_action=True),
            _outcome(pending, final=False, sessions=7),
        ]
    )
    return {"win": win, "loss": loss, "pending": pending}


async def test_summary_scores_the_latest_eligible_samples(client) -> None:
    await _seed(client.repo)

    response = client.get("/api/v1/ai-review/summary", params={"horizon": 20, "days": 180})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["horizon"] == 20 and body["days"] == 180
    assert body["total_records"] == 6  # the 400-day-old record is outside the look-back
    assert body["scored"] == 2  # win and loss
    assert body["pending"] == 1  # the proposal without a final outcome
    assert body["excluded"] == 2  # backdated + corporate action
    overall = body["overall"]
    assert overall["key"] == "all" and overall["count"] == 2
    assert overall["hits"] == 1 and overall["directional"] == 2
    # two samples are far below the threshold: counts only, no percentages
    assert body["min_samples"] == 30
    assert overall["bullish"] + overall["bearish"] == overall["paired"] == 2
    assert overall["signal_hits"] == 1
    assert overall["hit_rate"] is None and overall["signal_hit_rate"] is None
    assert {group["key"] for group in body["by_kind"]} == {"guide", "debate"}
    assert {group["key"] for group in body["by_stance"]} == {"bullish", "bearish"}
    assert {group["key"] for group in body["by_regime"]} == {"risk_on", "neutral"}
    assert {group["key"] for group in body["by_prompt_version"]} == {"v1", "d1"}


async def test_summary_filters_by_kind_and_horizon(client) -> None:
    await _seed(client.repo)

    debate = client.get("/api/v1/ai-review/summary", params={"kind": "debate"}).json()
    assert debate["total_records"] == 1 and debate["scored"] == 1
    five = client.get("/api/v1/ai-review/summary", params={"horizon": 5}).json()
    # the loss, the proposal and the split record have no 5-session row yet
    assert five["scored"] == 1 and five["pending"] == 3


def test_summary_with_no_records_is_empty(client) -> None:
    body = client.get("/api/v1/ai-review/summary").json()

    assert body["total_records"] == 0 and body["scored"] == 0
    assert body["overall"]["count"] == 0 and body["overall"]["hit_rate"] is None


@pytest.mark.parametrize(
    "params",
    [
        {"horizon": 7},
        {"days": 0},
        {"days": 731},
        {"kind": "other"},
    ],
)
def test_summary_validates_its_parameters(client, params) -> None:
    assert client.get("/api/v1/ai-review/summary", params=params).status_code == 422


async def test_records_page_newest_first_with_outcomes_and_no_user(client) -> None:
    ids = await _seed(client.repo)

    response = client.get("/api/v1/ai-review/records", params={"limit": 3})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 7 and len(body["items"]) == 3
    created = [item["created_at"] for item in body["items"]]
    assert created == sorted(created, reverse=True)
    assert "user_id" not in response.text and str(ME) not in response.text
    for item in body["items"]:
        assert "evidence" not in item and "text" not in item
    everything = client.get("/api/v1/ai-review/records", params={"limit": 200}).json()["items"]
    win = next(item for item in everything if item["id"] == str(ids["win"].id))
    assert [o["horizon"] for o in win["outcomes"]] == [5, 20]
    second = client.get("/api/v1/ai-review/records", params={"limit": 3, "offset": 3}).json()
    assert {i["id"] for i in second["items"]}.isdisjoint({i["id"] for i in body["items"]})


async def test_records_filter_by_kind_and_symbol(client) -> None:
    await _seed(client.repo)

    kind = client.get("/api/v1/ai-review/records", params={"kind": "proposal"}).json()
    assert kind["total"] == 1 and kind["items"][0]["symbol"] == "2412"
    symbol = client.get("/api/v1/ai-review/records", params={"symbol": "2330"}).json()
    assert symbol["total"] == 2


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"kind": "x"}])
def test_records_validate_their_parameters(client, params) -> None:
    assert client.get("/api/v1/ai-review/records", params=params).status_code == 422


async def test_record_detail_has_the_evidence_but_not_the_user(client) -> None:
    ids = await _seed(client.repo)

    response = client.get(f"/api/v1/ai-review/records/{ids['win'].id}")

    assert response.status_code == 200
    body = response.json()
    assert body["evidence"] == {"symbol_signal": {"score": 70}}
    assert body["text"] == "理由" and body["signal_score"] == 70.0
    assert len(body["outcomes"]) == 2
    assert "user_id" not in body and str(ME) not in response.text


async def test_a_later_backdated_rerun_keeps_the_earlier_sample(client) -> None:
    valid = _advice(symbol="2330")
    rerun = _advice(
        symbol="2330", as_of=valid.as_of, created_at=valid.created_at + timedelta(hours=1),
        backdated=True,
    )  # fmt: skip
    for record in (valid, rerun):
        await client.repo.save_advice(record)
    await client.repo.upsert_advice_outcomes([_outcome(valid), _outcome(rerun)])

    body = client.get("/api/v1/ai-review/summary").json()

    assert (body["scored"], body["pending"], body["excluded"]) == (1, 0, 1)


async def test_requests_with_the_same_entry_session_are_one_sample(client) -> None:
    friday = _advice(days_ago=12)
    saturday = _advice(days_ago=11, created_at=friday.created_at + timedelta(hours=14))
    for record in (friday, saturday):
        await client.repo.save_advice(record)
    await client.repo.upsert_advice_outcomes(
        [
            _outcome(friday, entry_date=friday.as_of, return_pct=-2.0),
            _outcome(saturday, entry_date=friday.as_of, return_pct=4.0),
        ]
    )

    body = client.get("/api/v1/ai-review/summary").json()

    # the newer request is the sample; the duplicate is counted nowhere
    assert (body["scored"], body["pending"], body["excluded"]) == (1, 0, 0)
    assert body["total_records"] == 2
    # bullish advice: a hit means the +4% row was scored, not the -2% one
    assert (body["overall"]["directional"], body["overall"]["hits"]) == (1, 1)


async def test_an_abandoned_sample_is_excluded_not_pending(client) -> None:
    abandoned = _advice(days_ago=ABANDON_AFTER_DAYS + 10, symbol="2330")
    waiting = _advice(days_ago=30, symbol="2317")
    for record in (abandoned, waiting):
        await client.repo.save_advice(record)

    body = client.get("/api/v1/ai-review/summary", params={"days": 365}).json()

    assert (body["scored"], body["pending"], body["excluded"]) == (0, 1, 1)


async def test_an_oversized_look_back_is_capped_with_a_warning(client, monkeypatch, caplog):
    monkeypatch.setattr(advice_review, "MAX_SUMMARY_RECORDS", 2)
    for days_ago in (5, 6, 7):
        await client.repo.save_advice(_advice(days_ago=days_ago))

    with caplog.at_level(logging.WARNING):
        body = client.get("/api/v1/ai-review/summary").json()

    assert body["total_records"] == 3 and body["pending"] == 2
    assert "only the newest 2 are summarised" in caplog.text


def test_the_summary_cap_is_twenty_thousand() -> None:
    assert advice_review.MAX_SUMMARY_RECORDS == 20_000


async def _seed_proposals(repo) -> dict[str, AdviceRecord]:
    other = uuid4()
    records = {
        "guide": _advice(user_id=other),
        "mine": _advice(kind="proposal", symbol="2412"),
        "theirs": _advice(kind="proposal", symbol="2603", user_id=other),
        "orphan": _advice(kind="proposal", symbol="1101", user_id=None),
    }
    for record in records.values():
        await repo.save_advice(record)
    await repo.upsert_advice_outcomes(
        [_outcome(records[name]) for name in ("mine", "theirs", "orphan")]
    )
    return records


def _listed(client) -> set[str]:
    body = client.get("/api/v1/ai-review/records", params={"limit": 200}).json()
    assert body["total"] == len(body["items"])
    return {item["id"] for item in body["items"]}


async def test_proposals_are_listed_only_for_their_owner(client) -> None:
    records = await _seed_proposals(client.repo)
    ids = {name: str(record.id) for name, record in records.items()}

    assert _listed(client) == {ids["guide"], ids["mine"]}
    Who.principal = Principal("api_key")
    assert _listed(client) == {ids["guide"]}
    Who.principal = Principal("user", user=_user(uuid4()))
    assert _listed(client) == {ids["guide"]}


async def test_someone_elses_proposal_answers_404(client) -> None:
    records = await _seed_proposals(client.repo)
    missing = client.get(f"/api/v1/ai-review/records/{uuid4()}")

    def status(name: str) -> int:
        response = client.get(f"/api/v1/ai-review/records/{records[name].id}")
        if response.status_code == 404:
            assert response.json() == missing.json()
        return response.status_code

    assert (status("guide"), status("mine"), status("theirs"), status("orphan")) == (
        200, 200, 404, 404,
    )  # fmt: skip
    Who.principal = Principal("api_key")
    assert (status("guide"), status("mine")) == (200, 404)


async def test_the_summary_still_counts_every_proposal(client) -> None:
    await _seed_proposals(client.repo)

    body = client.get("/api/v1/ai-review/summary", params={"kind": "proposal"}).json()

    assert body["total_records"] == 3 and body["scored"] == 3


def test_unknown_record_is_404(client) -> None:
    response = client.get(f"/api/v1/ai-review/records/{uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "advice record not found"}
    assert client.get("/api/v1/ai-review/records/not-a-uuid").status_code == 422


def test_the_review_api_needs_a_principal(repo, monkeypatch) -> None:
    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    app.dependency_overrides[_get_repository] = override
    try:
        with TestClient(app) as c:
            monkeypatch.setattr(get_settings(), "api_auth_enabled", True)
            assert c.get("/api/v1/ai-review/summary").status_code == 401
    finally:
        app.dependency_overrides.clear()


# --- MCP tools ---------------------------------------------------------------------


@pytest.fixture
def mcp_tools(client, monkeypatch):
    from contextlib import asynccontextmanager

    from quant_signal.adapters.mcp import server

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(server, "session_factory", session)
    monkeypatch.setattr(server, "PostgresQuantRepository", lambda _session: client.repo)
    monkeypatch.setattr(server, "create_llm_client", lambda _settings: Fake())
    monkeypatch.setattr(server, "create_judge_llm_client", lambda _settings: None)
    monkeypatch.setattr(type(server.settings), "llm_errors", lambda self: [])
    return server


async def test_mcp_guide_and_debate_are_recorded_on_the_mcp_channel(mcp_tools, client) -> None:
    guide = await mcp_tools.generate_llm_analysis(SYMBOL, as_of=THU.isoformat())
    debate = await mcp_tools.generate_debate_analysis(SYMBOL, as_of=THU.isoformat())

    assert guide["judgement"]["stance"] == "bullish" and "bull_case" in debate
    records = {record.kind: record for record in _records(client.repo)}
    assert set(records) == {"guide", "debate"}
    assert all(r.channel == "mcp" and r.user_id is None for r in records.values())
