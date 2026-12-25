"""The playbook contract: rulebook validation, the odds that must come as a group, the
TypeScript twins, and the storage behaviour (memory here; ``test_playbook_postgres.py`` runs
the same checks against Postgres)."""

from __future__ import annotations

import copy
import re
import shlex
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from quant_signal.application import playbook_debate
from quant_signal.domain import playbook as domain
from quant_signal.domain import playbook_paper
from quant_signal.domain.playbook import (
    Holding,
    Odds,
    OddsSet,
    OddsSlice,
    PlaybookDay,
    PlaybookDebateRecord,
    PlaybookStats,
    PlaybookTradeRecord,
    Rulebook,
)
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

ACTIVE_RULEBOOK = {
    "id": "quarter_line_lists",
    "version": 1,
    "status": "active",
    "label": "季線＋雙名單 v1",
    "designed_on": "2026-12-23",
    "active_since": None,
    "stats_checked": False,
    "min_turnover": 50000000,
    "market": {"kind": "quarter_line", "index": "TW", "window": 60, "confirm": 3},
    "setups": [
        {
            "key": "surprise",
            "label": "營收驚奇",
            "preset": "revenue_surprise",
            "top_n": 20,
            "keep_top": 60,
        },
        {
            "key": "chips",
            "label": "強勢籌碼",
            "preset": "chip_momentum",
            "top_n": 20,
            "keep_top": 60,
        },
    ],
    "entry": {"trigger": "weekly_review", "valid_sessions": 5},
    "exits": [{"kind": "market_off"}, {"kind": "rank_drop"}],
    "avoid": [
        {"kind": "disposition"},
        {"kind": "margin_crowded_weak", "usage_top_pct": 10, "ret_60d_bottom_pct": 30},
    ],
    "cost": {"buy_pct": 0.2425, "sell_pct": 0.5425},
    "gate": {"min_trades": 150, "min_entry_dates": 30},
    "evidence_grades": {"stock.rank.surprise": "tested_useful", "flow.trust_streak": "untested"},
}

SHADOW_RULEBOOK = {
    **ACTIVE_RULEBOOK,
    "id": "revenue_hold",
    "status": "shadow",
    "entry": {"trigger": "revenue_day", "valid_sessions": 5},
    "exits": [
        {"kind": "time_stop", "sessions": 60, "restart_on_relist": False},
        {"kind": "take_profit", "pct": 20, "fraction": 0.5},
    ],
    "avoid": [{"kind": "disposition"}],
}


# --------------------------------------------------------------------------- the rulebook


@pytest.mark.parametrize("data", [ACTIVE_RULEBOOK, SHADOW_RULEBOOK])
def test_the_two_first_rulebooks_fit_the_model(data) -> None:
    book = Rulebook.model_validate(data)
    assert book.ref().id == data["id"]
    assert Rulebook.model_validate(book.model_dump(mode="json")) == book


@pytest.mark.parametrize(
    "market",
    [
        {"kind": "two_lines", "windows": [20, 60], "confirm": 3, "levels": [0.3, 0.65, 1.0]},
        {"kind": "always"},
    ],
)
def test_the_other_market_kinds_load(market) -> None:
    Rulebook.model_validate({**ACTIVE_RULEBOOK, "market": market})


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(extra=1),
        lambda d: d["market"].update(kind="breadth"),
        lambda d: d["exits"].append({"kind": "stop_loss", "pct": 8}),
        lambda d: d["avoid"].append({"kind": "attention"}),
        lambda d: d["entry"].update(trigger="daily"),
        lambda d: d["setups"][0].update(keep_top=5),
        lambda d: d["setups"][1].update(key="surprise"),
        lambda d: d["exits"].append({"kind": "market_off"}),
        lambda d: d["exits"].clear(),
    ],
)
def test_a_rulebook_with_something_unknown_or_inconsistent_is_refused(change) -> None:
    data = copy.deepcopy(ACTIVE_RULEBOOK)
    change(data)
    with pytest.raises(ValidationError):
        Rulebook.model_validate(data)


# --------------------------------------------------------------------------- odds

ODDS = {
    "trades": 200,
    "entry_dates": 40,
    "unfilled": 3,
    "open_trades": 2,
    "win_rate_pct": 47.0,
    "avg_win_pct": 14.0,
    "avg_loss_pct": -7.0,
    "payoff": 2.0,
    "breakeven_win_pct": 33.3,
    "expectancy_pct": 2.1,
    "median_pct": -0.8,
    "worst_pct": -41.0,
    "win_rate_low": 43.0,
    "win_rate_high": 51.0,
    "expectancy_low": 0.6,
    "expectancy_high": 3.7,
    "mae_p90_pct": -18.0,
    "median_sessions": 34,
    "after_design_trades": 0,
    "first_day": date(2019, 5, 3),
    "last_day": date(2026, 12, 18),
    "designed_on": date(2026, 12, 23),
}


@pytest.mark.parametrize("field", ["win_rate_pct", "payoff", "expectancy_pct", "median_pct"])
def test_odds_without_one_of_the_group_are_refused(field) -> None:
    Odds.model_validate(ODDS)
    with pytest.raises(ValidationError):
        Odds.model_validate({k: v for k, v in ODDS.items() if k != field})
    with pytest.raises(ValidationError):
        Odds.model_validate({**ODDS, field: None})


def test_a_slice_hides_win_rate_payoff_and_median_together() -> None:
    values = {
        "label": "2025",
        "first_day": date(2025, 1, 3),
        "last_day": date(2025, 12, 26),
        "trades": 3,
        "expectancy_pct": 1.0,
    }
    OddsSlice.model_validate({**values, "win_rate_pct": None, "payoff": None, "median_pct": None})
    with pytest.raises(ValidationError):
        OddsSlice.model_validate(
            {**values, "win_rate_pct": 100.0, "payoff": None, "median_pct": 1.0}
        )


# --------------------------------------------------------------------------- the dashboard


def _typescript_fields(file: str = "playbook.ts") -> dict[str, set[str]]:
    source = (ROOT / "frontend/lib/api" / file).read_text(encoding="utf-8")
    found: dict[str, set[str]] = {}
    bases: dict[str, str] = {}
    pattern = re.compile(r"^export type (\w+) = (?:(\w+) & )?\{\n(.*?)^\};", re.M | re.S)
    for name, base, body in pattern.findall(source):
        found[name] = set(re.findall(r"^  (\w+)\??:", body, re.M))
        if base:
            bases[name] = base
    for name, base in bases.items():
        found[name] |= found[base]
    return found


TYPESCRIPT_TYPES = (
    "RulebookRef OddsSlice Odds OddsSet Fact MissingFact Condition Level Contradiction "
    "AvoidReason SetupMatch EntryPlan ExitPlan TriggeredExit HoldingVerdict HoldingInput "
    "HoldingItem HoldingsResponse PlaybookVerdict TodayMarket TodayEntry TodayList DroppedEntry "
    "RecordLine PlaybookToday RulebookSetupView RulebookView RulesResponse PlaybookTrade "
    "RecordSummary RecordResponse TextPart CheckResult DebateClaim DebateConcession DebateSide "
    "WatchItem DebateRule DebateResult DebatePreview PlaybookDebate"
).split()


def test_typescript_types_have_the_same_field_names() -> None:
    typescript = _typescript_fields()
    # RecordQuery is the request's query string, not a model.
    assert set(typescript) - {"RecordQuery"} == set(TYPESCRIPT_TYPES)
    for name in TYPESCRIPT_TYPES:
        assert typescript[name] == set(getattr(domain, name).model_fields), name


def test_the_paper_accounts_types_have_the_same_field_names() -> None:
    typescript = _typescript_fields("playbook-paper.ts")
    assert set(typescript) == {"PlaybookPaper", "PlaybookPaperAccount"}
    for name, fields in typescript.items():
        assert fields == set(getattr(playbook_paper, name).model_fields), name


# --------------------------------------------------------------------------- settings


def test_the_playbook_is_on_and_the_debate_off(monkeypatch) -> None:
    monkeypatch.delenv("PLAYBOOK_ENABLED", raising=False)
    monkeypatch.delenv("PLAYBOOK_DEBATE_ENABLED", raising=False)
    settings = Settings(_env_file=None)
    assert settings.playbook_enabled and not settings.playbook_debate_enabled


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.coolify.yml"])
def test_both_compose_files_pass_the_settings_to_the_app(name) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    app_env = text.split("environment: &app-env", 1)[1].split("command:", 1)[0]
    assert "PLAYBOOK_ENABLED: ${PLAYBOOK_ENABLED:-true}" in app_env
    assert "PLAYBOOK_DEBATE_ENABLED: ${PLAYBOOK_DEBATE_ENABLED:-false}" in app_env
    assert "PLAYBOOK_DEBATE_DAILY_CAP: ${PLAYBOOK_DEBATE_DAILY_CAP:-150}" in app_env


@pytest.mark.parametrize(
    "path", ["docker-compose.yml", "docker-compose.coolify.yml", "deploy/coolify/split/api.yml"]
)
def test_the_api_ends_its_debates_before_it_is_killed(path) -> None:
    """Without a limit uvicorn waits for open streams before it runs the shutdown hook that
    refunds running debates, and the container is killed 10 s after it is told to stop."""
    service = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"]["api"]
    shell, flag, script = shlex.split(service["command"])
    assert (shell, flag) == ("sh", "-c")
    # One line: a line break would end the command before its last option.
    server = shlex.split(script.split("&&")[1].strip().splitlines()[0])
    wait = int(server[server.index("--timeout-graceful-shutdown") + 1])
    assert wait + playbook_debate.STOP_WAIT_SECONDS <= 9
    assert "stop_grace_period" not in service  # the default, which the limit above relies on


@pytest.mark.parametrize("name", ["api", "mcp", "worker", "quotes"])
def test_the_split_deployment_can_switch_the_playbook_too(name) -> None:
    path = ROOT / "deploy" / "coolify" / "split" / f"{name}.yml"
    text = path.read_text(encoding="utf-8")
    assert "PLAYBOOK_ENABLED: ${PLAYBOOK_ENABLED:-true}" in text
    if name in ("api", "mcp"):
        assert "PLAYBOOK_DEBATE_ENABLED: ${PLAYBOOK_DEBATE_ENABLED:-false}" in text
    if name == "api":
        assert "PLAYBOOK_DEBATE_DAILY_CAP: ${PLAYBOOK_DEBATE_DAILY_CAP:-150}" in text


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.coolify.yml"])
def test_the_ingest_service_gets_the_switch(name) -> None:
    """The daily record runs in ``quotes``, which has an environment of its own."""
    text = (ROOT / name).read_text(encoding="utf-8")
    quotes = text.split("\n  quotes:\n", 1)[1].split("\n  postgres:\n", 1)[0]
    assert "PLAYBOOK_ENABLED: ${PLAYBOOK_ENABLED:-true}" in quotes


# --------------------------------------------------------------------------- storage
# ``repo`` is a PlaybookRepository; ``tag`` keeps rows of one run apart in a shared database.


def make_trade(tag: str, **changes) -> PlaybookTradeRecord:
    values = {
        "id": uuid4(),
        "rulebook_id": tag,
        "version": 1,
        "setup": "surprise",
        "symbol": "2383.TW",
        "name": "示例電子",
        "review_date": date(2026, 12, 18),
        "book": "live",
        "state": "pending",
        "rulebook": ACTIVE_RULEBOOK,
        "evidence": {"rank": 3},
        "promised_odds": None,
    }
    return PlaybookTradeRecord.model_validate({**values, **changes})


def make_debate(tag: str, **changes) -> PlaybookDebateRecord:
    values = {
        "id": uuid4(),
        "symbol": "2383.TW",
        "as_of": date(2026, 12, 23),
        "evidence_hash": tag,
        "prompt_version": "v1",
        "model": "sample-model",
        "status": "running",
        "stage": "arguing",
        "started_at": NOW,
    }
    return PlaybookDebateRecord.model_validate({**values, **changes})


async def check_days(repo, tag: str) -> None:
    day = PlaybookDay(
        rulebook_id=tag,
        version=1,
        trading_date=date(2026, 12, 22),
        review_date=date(2026, 12, 18),
        data_complete=False,
        payload={"as_of": "2026-12-22", "lists": []},
        created_at=NOW,
    )
    later = day.model_copy(update={"trading_date": date(2026, 12, 23)})
    await repo.save_playbook_day(day)
    await repo.save_playbook_day(later)
    complete = day.model_copy(update={"data_complete": True, "payload": {"lists": [1]}})
    await repo.save_playbook_day(complete)
    assert await repo.get_playbook_day(tag, 1, day.trading_date) == complete
    assert await repo.get_playbook_day(tag, 2, day.trading_date) is None
    assert await repo.latest_playbook_day(tag, 1) == later
    assert await repo.latest_playbook_day(tag, 2) is None
    assert await repo.list_playbook_days(tag, 1) == [later, complete]
    assert await repo.list_playbook_days(tag, 1, until=day.trading_date) == [complete]
    assert await repo.list_playbook_days(tag, 1, since=later.trading_date) == [later]
    assert await repo.list_playbook_days(tag, 1, limit=1) == [later]
    assert await repo.first_playbook_day(tag, 1) == day.trading_date


async def check_trades(repo, tag: str) -> None:
    first = make_trade(tag)
    assert await repo.add_playbook_trade(first)
    # The same key again, under another id, changes nothing.
    assert not await repo.add_playbook_trade(make_trade(tag, name="changed"))
    shadow = make_trade(tag, book="shadow")
    older = make_trade(tag, symbol="2345.TW", review_date=date(2026, 12, 11), state="closed")
    other = make_trade(tag, version=2, promised_odds={"win_rate_pct": 47.0})
    for trade in (shadow, older, other):
        assert await repo.add_playbook_trade(trade)

    trades, total = await repo.list_playbook_trades(rulebook_id=tag)
    assert total == 4
    assert trades == [first, other, shadow, older]
    page, total = await repo.list_playbook_trades(rulebook_id=tag, limit=2, offset=1)
    assert (page, total) == ([other, shadow], 4)
    assert await repo.list_playbook_trades(rulebook_id=tag, version=2) == ([other], 1)
    assert await repo.list_playbook_trades(rulebook_id=tag, book="shadow") == ([shadow], 1)
    assert await repo.list_playbook_trades(rulebook_id=tag, state="closed") == ([older], 1)
    assert await repo.list_playbook_trades(rulebook_id=tag, symbol="2345.TW") == ([older], 1)
    assert await repo.list_playbook_trades(rulebook_id=tag, setup="chips") == ([], 0)
    # The same trades without the stored evidence and rulebook.
    assert await repo.list_playbook_results(rulebook_id=tag) == [t.public() for t in trades]
    assert await repo.list_playbook_results(rulebook_id=tag, version=1, book="live") == [
        first.public(),
        older.public(),
    ]
    assert await repo.list_playbook_results(rulebook_id=tag, setup="chips") == []
    unfinished = [
        t for t in await repo.list_unfinished_playbook_trades() if t.rulebook_id == tag
    ]
    assert unfinished == [first, other, shadow]

    moved = first.model_copy(
        update={
            "state": "open",
            "entry_date": date(2026, 12, 21),
            "entry_close": 268.0,
            "sessions": 1,
            "progress": {"half_sold": False, "last": "2026-12-21"},
            # Not mutable: kept as recorded.
            "name": "changed",
            "evidence": {},
            "rulebook": {},
        }
    )
    assert await repo.update_playbook_trade(moved)
    assert not await repo.update_playbook_trade(make_trade(tag))
    stored, _ = await repo.list_playbook_trades(rulebook_id=tag, version=1, state="open")
    assert stored == [
        moved.model_copy(
            update={"name": first.name, "evidence": first.evidence, "rulebook": first.rulebook}
        )
    ]


async def check_stats(repo, tag: str) -> None:
    old = PlaybookStats(
        rulebook_id=tag,
        version=1,
        spec_hash="h",
        batch=uuid4(),
        setups={"surprise": OddsSet(setup="surprise", label="營收驚奇", normal=Odds(**ODDS))},
        computed_at=NOW,
        seconds=12.5,
    )
    new = old.model_copy(update={"batch": uuid4(), "computed_at": NOW + timedelta(hours=1)})
    await repo.save_playbook_stats(old)
    await repo.save_playbook_stats(new)
    await repo.save_playbook_stats(old.model_copy(update={"seconds": 9.0}))
    found = await repo.get_playbook_stats(tag, 1, "h", old.batch)
    assert found == old.model_copy(update={"seconds": 9.0})
    assert await repo.get_playbook_stats(tag, 1, "other", old.batch) is None
    assert await repo.get_playbook_stats(tag, 1, "h", old.batch, stats_version=99) is None
    assert await repo.latest_playbook_stats(tag, 1, "h") == new
    assert await repo.latest_playbook_stats(tag, 2, "h") is None


async def check_holdings(repo, first_user, second_user) -> None:
    mine = Holding(
        user_id=first_user,
        symbol="2383.TW",
        entry_date=date(2026, 12, 1),
        cost_price=268.0,
        updated_at=NOW,
    )
    also = mine.model_copy(update={"symbol": "2345.TW", "cost_price": None})
    theirs = mine.model_copy(update={"user_id": second_user, "cost_price": 1.0})
    for holding in (mine, also, theirs):
        await repo.save_playbook_holding(holding)
    changed = mine.model_copy(update={"entry_date": date(2026, 12, 2)})
    await repo.save_playbook_holding(changed)
    assert await repo.list_playbook_holdings(first_user) == [also, changed]
    assert await repo.list_playbook_holdings(second_user) == [theirs]
    assert await repo.get_playbook_holding(second_user, "2345.TW") is None
    assert not await repo.delete_playbook_holding(second_user, "2345.TW")
    assert await repo.delete_playbook_holding(first_user, "2383.TW")
    assert await repo.get_playbook_holding(first_user, "2383.TW") is None
    assert await repo.get_playbook_holding(second_user, "2383.TW") == theirs


async def check_debates(repo, tag: str) -> None:
    stale_before = NOW - timedelta(minutes=10)
    first = make_debate(tag)
    stored, claimed = await repo.start_playbook_debate(first, stale_before=stale_before)
    assert claimed and stored == first
    stored, claimed = await repo.start_playbook_debate(make_debate(tag), stale_before=stale_before)
    assert not claimed and stored == first

    # Running too long: claimed again under the same id, and the abandoned run cannot write.
    later = NOW + timedelta(minutes=11)
    stored, claimed = await repo.start_playbook_debate(
        make_debate(tag, started_at=later), stale_before=later - timedelta(minutes=10)
    )
    assert claimed and stored.id == first.id and stored.started_at == later
    assert not await repo.update_playbook_debate(
        first.id, started_at=NOW, status="done", stage="done"
    )
    assert await repo.update_playbook_debate(
        first.id,
        started_at=later,
        status="failed",
        stage="judging",
        error="boom",
        finished_at=later,
    )
    stored, claimed = await repo.start_playbook_debate(
        make_debate(tag, started_at=later), stale_before=stale_before
    )
    assert claimed and stored.status == "running" and stored.error is None
    assert await repo.update_playbook_debate(
        first.id,
        started_at=later,
        status="done",
        stage="done",
        payload={"view": "agree"},
        tokens={"input": 10},
        seconds=3.5,
        finished_at=later,
    )
    done = await repo.get_playbook_debate(first.id)
    assert done is not None and done.payload == {"view": "agree"} and done.seconds == 3.5
    stored, claimed = await repo.start_playbook_debate(make_debate(tag), stale_before=later)
    assert not claimed and stored == done
    assert await repo.get_playbook_debate(uuid4()) is None

    # What a failed attempt spent stays on the row when it is claimed again, and both count.
    spent = {"totals": {"calls": 3}, "started_at": later.isoformat()}
    retried = make_debate(tag, symbol=f"{tag[:18]}r.TW", started_at=later)
    before = await repo.count_playbook_debate_starts(later)
    await repo.start_playbook_debate(retried, stale_before=stale_before)
    failure = {"status": "failed", "stage": "judging"}
    assert await repo.update_playbook_debate(
        retried.id, started_at=later, tokens=spent, error="boom", **failure
    )
    last = later + timedelta(minutes=1)
    stored, claimed = await repo.start_playbook_debate(
        make_debate(tag, symbol=retried.symbol, started_at=last), stale_before=stale_before
    )
    assert claimed and stored.tokens == spent and stored.error is None
    assert await repo.count_playbook_debate_starts(later) == before + 2
    assert await repo.count_playbook_debate_starts(last + timedelta(seconds=1)) == 0
    # A claim given back before anything ran is neither counted nor found.
    assert await repo.update_playbook_debate(
        retried.id, started_at=last, tokens={"earlier": {"started": []}}, **failure
    )
    assert await repo.count_playbook_debate_starts(later) == before
    assert await repo.latest_playbook_debate(retried.symbol) is None

    symbol = f"{tag[:20]}.TW"
    older = make_debate(tag, symbol=symbol, as_of=date(2026, 12, 22))
    newer = make_debate(tag, symbol=symbol)
    for record in (older, newer):
        await repo.start_playbook_debate(record, stale_before=stale_before)
    assert await repo.latest_playbook_debate(symbol) == newer
    assert await repo.latest_playbook_debate(symbol, as_of=older.as_of) == older
    assert await repo.latest_playbook_debate(symbol, as_of=date(2026, 1, 1)) is None
    assert await repo.latest_playbook_debate(symbol, status="done") is None
    assert await repo.update_playbook_debate(
        older.id, started_at=NOW, status="done", stage="done", payload={"view": "agree"}
    )
    found = await repo.latest_playbook_debate(symbol, status="done")
    assert found is not None and found.id == older.id
    key = (tag, "v1", "sample-model")
    assert await repo.latest_playbook_debate(symbol, status="done", key=key) == found
    assert await repo.latest_playbook_debate(symbol, key=(tag, "v2", "sample-model")) is None


async def check_usage(repo, user_id) -> None:
    day = date(2026, 12, 23)
    assert await repo.refund_usage(user_id, "llm", day) == 0
    assert await repo.consume_usage(user_id, "llm", day, limit=2) == (True, 1)
    assert await repo.consume_usage(user_id, "llm", day, limit=2) == (True, 2)
    assert await repo.refund_usage(user_id, "llm", day) == 1
    assert await repo.refund_usage(user_id, "llm", day) == 0
    assert await repo.refund_usage(user_id, "llm", day) == 0
    assert await repo.consume_usage(user_id, "llm", day, limit=2) == (True, 1)


async def test_memory_days() -> None:
    await check_days(MemoryQuantRepository(), "book")


async def test_memory_trades() -> None:
    await check_trades(MemoryQuantRepository(), "book")


async def test_memory_stats() -> None:
    await check_stats(MemoryQuantRepository(), "book")


async def test_memory_holdings() -> None:
    await check_holdings(MemoryQuantRepository(), uuid4(), uuid4())


async def test_memory_debates() -> None:
    await check_debates(MemoryQuantRepository(), "book")


async def test_memory_usage_is_never_refunded_below_zero() -> None:
    await check_usage(MemoryQuantRepository(), uuid4())


async def test_memory_readers_return_copies() -> None:
    repo = MemoryQuantRepository()
    trade = make_trade("book")
    await repo.add_playbook_trade(trade)
    trade.progress["changed"] = True
    found, _ = await repo.list_playbook_trades()
    found[0].evidence["rank"] = 99
    again, _ = await repo.list_playbook_trades()
    assert again[0].progress == {} and again[0].evidence == {"rank": 3}


def test_the_stored_records_answer_without_their_internals() -> None:
    trade = make_trade("book")
    assert "rulebook" not in trade.public().model_dump()
    debate = make_debate("book").public()
    assert debate.result is None and debate.disclaimer == domain.DISCLAIMER
