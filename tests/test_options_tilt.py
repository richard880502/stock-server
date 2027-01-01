"""The foreign option tilt indicator, its FinMind history source and its endpoint."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from statistics import fmean, stdev

import httpx
import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application import options_history as history
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.derivatives_data import recent_sessions
from quant_signal.application.options_tilt import OptionsTiltService
from quant_signal.domain import options_tilt as tilt
from quant_signal.domain.derivatives import OptionsInstitutionalDay
from quant_signal.domain.market_position import IndexClose
from quant_signal.domain.options_tilt import options_tilt, z_scores
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers import finmind as src
from quant_signal.infrastructure.providers import taifex

SIDES = ("買權", "賣權")
INVESTOR_NAMES = ("自營商", "投信", "外資及陸資")


def item(day: str, side: str, investor: str, **values: int) -> dict:
    base = dict.fromkeys(src.FIELDS.values(), 0)
    return {
        "option_id": "TXO",
        "date": day,
        "call_put": side,
        "institutional_investors": investor,
        **base,
        **values,
    }


def payload(rows: list[dict], msg: str = "success") -> str:
    return json.dumps({"msg": msg, "status": 200, "data": rows}, ensure_ascii=False)


def full_day(day: date) -> list[dict]:
    return [item(day.isoformat(), side, who) for side in SIDES for who in INVESTOR_NAMES]


# --- parser and client -----------------------------------------------------------------

TWO_DAYS = [
    item(
        "2019-01-02",
        "買權",
        "自營商",
        long_deal_volume=219221,
        long_deal_amount=324417,
        short_deal_volume=278401,
        short_deal_amount=418310,
        long_open_interest_balance_volume=56900,
        long_open_interest_balance_amount=119572,
        short_open_interest_balance_volume=95610,
        short_open_interest_balance_amount=163224,
    ),
    item("2019-01-03", "賣權", "外資及陸資", long_open_interest_balance_amount=7),
    item("2019-01-03", "買權", "外資"),
    item("2019-01-03", "賣權", "投信"),
]


def test_parser_maps_long_to_buy_and_short_to_sell() -> None:
    rows = src.parse_options_institutional(payload(TWO_DAYS))
    first = rows[0]
    assert (first.trading_date, first.call_put, first.investor) == (
        date(2019, 1, 2),
        "CALL",
        "dealer",
    )
    assert (first.buy_trade_contracts, first.buy_trade_value_ntd_k) == (219221, 324417)
    assert (first.sell_trade_contracts, first.sell_trade_value_ntd_k) == (278401, 418310)
    assert (first.buy_oi_contracts, first.buy_oi_value_ntd_k) == (56900, 119572)
    assert (first.sell_oi_contracts, first.sell_oi_value_ntd_k) == (95610, 163224)
    assert first.source == "finmind" and first.contract == "TXO"
    assert first.available_at == taifex.available_at(date(2019, 1, 2))
    assert [(r.call_put, r.investor) for r in rows[1:]] == [
        ("PUT", "foreign"),
        ("CALL", "foreign"),
        ("PUT", "trust"),
    ]


def test_parser_rejects_unexpected_payloads() -> None:
    broken = item("2019-01-02", "買權", "投信")
    del broken["long_deal_volume"]
    for bad in (
        payload([], msg="Your level is free."),
        "<html></html>",
        "[]",
        json.dumps({"msg": "success"}),
        payload([broken]),
        payload([item("2019-01-02", "買權", "不明")]),
        payload([item("2019-01-02", "買權", "投信", long_deal_volume=None)]),
    ):
        with pytest.raises(ValueError):
            src.parse_options_institutional(bad)
    assert src.parse_options_institutional(payload([])) == []


async def test_client_sends_the_query_and_raises_on_refusal() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200 if len(seen) == 1 else 402, text=payload([]))

    client = src.FinMindClient(
        client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
        request_interval_seconds=0,
    )
    await client.fetch_options_institutional(date(2019, 1, 1), date(2019, 12, 31))
    assert dict(seen[0].url.params) == {
        "dataset": "TaiwanOptionInstitutionalInvestors",
        "data_id": "TXO",
        "start_date": "2019-01-01",
        "end_date": "2019-12-31",
    }
    with pytest.raises(src.FinMindUnavailable):
        await client.fetch_options_institutional(date(2019, 1, 1), date(2019, 1, 2))
    assert src.FinMindClient().request_interval_seconds >= 3


# --- back-fill and fallback -------------------------------------------------------------


class FakeFinMind:
    def __init__(self, days: list[date] | None = None, fail: bool = False) -> None:
        self.requests: list[tuple[date, date]] = []
        self.days, self.fail = days or [], fail
        self.incomplete: set[date] = set()

    async def fetch_options_institutional(self, start: date, end: date) -> str:
        self.requests.append((start, end))
        if self.fail:
            raise src.FinMindUnavailable("FinMind answered 402")
        rows: list[dict] = []
        for day in self.days:
            if start <= day <= end:
                rows += full_day(day)[: 5 if day in self.incomplete else 6]
        return payload(rows)


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=TAIPEI).astimezone(UTC)


NOW = at(date(2026, 11, 28), 12)  # a Saturday


async def store_official(repo: MemoryQuantRepository, days: list[date]) -> None:
    rows = [
        r.model_copy(update={"source": "taifex", "buy_oi_value_ntd_k": 99})
        for day in days
        for r in src.parse_options_institutional(payload(full_day(day)))
    ]
    await repo.upsert_options_institutional(rows)


async def refresh(repo, finmind, now=NOW, attempts=None, **kwargs):
    kwargs.setdefault("history_start", date(2024, 6, 3))
    return await history.refresh_options_history(
        repo, finmind, now=now, attempts={} if attempts is None else attempts, **kwargs
    )


async def up_to_date_repo() -> MemoryQuantRepository:
    """Official rows for every session of 2026 up to NOW: nothing recent is missing."""
    repo = MemoryQuantRepository()
    this_year = [d for d in recent_sessions(date(2026, 11, 27), 240) if d.year == 2026]
    await store_official(repo, this_year)
    return repo


async def covered(repo, periods: list[str]) -> dict:
    return await repo.list_fetch_coverage(history.SOURCE, history.DATASET, "*", periods)


def sessions_of(start: date, end: date) -> list[date]:
    return history._sessions_between(start, end)


async def test_history_goes_newest_year_first_within_the_budget_and_only_once() -> None:
    repo = await up_to_date_repo()
    year_2025 = sessions_of(date(2025, 1, 1), date(2025, 12, 31))
    short = year_2025[40]
    finmind = FakeFinMind(year_2025 + sessions_of(date(2024, 6, 3), date(2024, 12, 31)))
    finmind.incomplete = {short}
    kept = 6 * (len(year_2025) - 1)
    assert await refresh(repo, finmind) == kept
    assert finmind.requests == [(date(2025, 1, 1), date(2025, 12, 31))]
    stored = await repo.options_institutional_dates(date(2025, 1, 1), date(2025, 12, 31))
    assert stored == set(year_2025) - {short}  # the five-row day is skipped
    entry = (await covered(repo, ["2025"]))["2025"]
    assert (entry.status, entry.row_count) == ("ok", kept)
    assert await refresh(repo, finmind) > 0
    assert finmind.requests[-1] == (date(2024, 6, 3), date(2024, 12, 31))
    assert await refresh(repo, finmind) == 0 and len(finmind.requests) == 2


async def test_budget_of_two_fetches_two_years_in_one_tick() -> None:
    finmind = FakeFinMind(sessions_of(date(2024, 6, 3), date(2025, 12, 31)))
    repo = await up_to_date_repo()
    await refresh(repo, finmind, request_budget=2)
    assert [start.year for start, _ in finmind.requests] == [2025, 2024]
    assert {e.status for e in (await covered(repo, ["2025", "2024"])).values()} == {"ok"}


async def test_a_short_or_empty_year_is_not_recorded_and_is_asked_again_later() -> None:
    repo, attempts = await up_to_date_repo(), {}
    year_2025 = sessions_of(date(2025, 1, 1), date(2025, 12, 31))
    finmind = FakeFinMind(year_2025[:50] + sessions_of(date(2024, 6, 3), date(2024, 12, 31)))
    assert await refresh(repo, finmind, attempts=attempts) == 300  # what came back is kept
    assert not await covered(repo, ["2025"])
    # half an hour later the short year is left alone and the next one is fetched
    await refresh(repo, finmind, attempts=attempts, now=NOW + timedelta(minutes=30))
    assert [start.year for start, _ in finmind.requests] == [2025, 2024]
    assert list(await covered(repo, ["2025", "2024"])) == ["2024"]
    finmind.days = year_2025
    await refresh(repo, finmind, attempts=attempts, now=NOW + timedelta(hours=2, minutes=1))
    assert finmind.requests[-1][0].year == 2025 and await covered(repo, ["2025"])


async def test_official_rows_are_never_replaced() -> None:
    repo = await up_to_date_repo()
    day = date(2025, 12, 31)
    await store_official(repo, [day])
    assert await refresh(repo, FakeFinMind([day])) == 0
    rows = await repo.options_institutional_history("foreign", NOW)
    kept = [r for r in rows if r.trading_date == day]
    assert {(r.source, r.buy_oi_value_ntd_k) for r in kept} == {("taifex", 99)}


async def test_fallback_only_when_the_feed_is_behind_and_at_most_every_two_hours() -> None:
    sessions = recent_sessions(date(2026, 11, 27), 60)
    repo = MemoryQuantRepository()
    await store_official(repo, sessions[:-2])
    finmind, attempts = FakeFinMind(), {}
    no_history = {"history_start": date(2026, 11, 2), "attempts": attempts}
    # 20:00 on the 27th: only the 26th is overdue (the 27th has until 21:00)
    friday = date(2026, 11, 27)
    await refresh(repo, finmind, now=at(friday, 20), **no_history)
    assert finmind.requests == [(sessions[-2], friday)]
    await refresh(repo, finmind, now=at(friday, 21), **no_history)
    assert len(finmind.requests) == 1  # throttled
    finmind.days = sessions[-2:]
    assert await refresh(repo, finmind, now=at(friday, 22) + timedelta(minutes=1), **no_history)
    assert len(finmind.requests) == 2
    await refresh(repo, finmind, now=at(date(2026, 11, 28), 12), **no_history)
    assert len(finmind.requests) == 2  # nothing missing any more


async def test_not_overdue_and_trading_window_make_no_request() -> None:
    sessions = recent_sessions(date(2026, 11, 27), 60)
    repo = MemoryQuantRepository()
    await store_official(repo, sessions[:-1])
    finmind = FakeFinMind()
    start = {"history_start": date(2026, 11, 2)}
    await refresh(repo, finmind, now=at(date(2026, 11, 27), 20), **start)  # within the grace
    assert finmind.requests == []
    # a session morning: nothing at all, although years of history are pending
    await refresh(repo, finmind, now=at(date(2026, 11, 27), 10))
    assert finmind.requests == []
    await refresh(repo, finmind, now=at(date(2026, 11, 27), 22), **start)
    assert finmind.requests == [(date(2026, 11, 27), date(2026, 11, 27))]


async def test_older_holes_of_the_current_year_are_fetched_once() -> None:
    sessions = recent_sessions(date(2026, 11, 27), 30)
    repo = MemoryQuantRepository()
    await store_official(repo, sessions)
    finmind = FakeFinMind(sessions_of(date(2026, 1, 1), sessions[0] - timedelta(days=1)))
    await refresh(repo, finmind, history_start=date(2026, 1, 1))
    assert finmind.requests[0][0] == date(2026, 1, 1) and finmind.requests[0][1] < sessions[0]
    await refresh(repo, finmind, history_start=date(2026, 1, 1))
    assert len(finmind.requests) == 1 and await covered(repo, ["2026-ytd"])


async def test_a_failed_coverage_write_does_not_repeat_the_download_next_tick() -> None:
    repo, attempts = await up_to_date_repo(), {}
    finmind = FakeFinMind(sessions_of(date(2024, 6, 3), date(2025, 12, 31)))
    record = repo.record_fetch_coverage

    async def broken(_entries):
        raise RuntimeError("database went away")

    repo.record_fetch_coverage = broken
    with pytest.raises(RuntimeError):  # the worker's feed wrapper logs it and rolls back
        await refresh(repo, finmind, attempts=attempts)
    repo.record_fetch_coverage = record
    await refresh(repo, finmind, attempts=attempts, now=NOW + timedelta(seconds=5))
    assert [start.year for start, _ in finmind.requests] == [2025, 2024]
    await refresh(repo, finmind, attempts=attempts, now=NOW + timedelta(hours=2, minutes=1))
    assert [start.year for start, _ in finmind.requests] == [2025, 2024, 2025]
    assert set(await covered(repo, ["2025", "2024"])) == {"2025", "2024"}


async def test_failures_back_off_and_never_raise() -> None:
    repo, finmind, attempts = MemoryQuantRepository(), FakeFinMind(fail=True), {}
    assert await refresh(repo, finmind, attempts=attempts, request_budget=5) == 0
    assert len(finmind.requests) == 1  # a refusal ends the tick
    await refresh(repo, finmind, attempts=attempts, now=NOW + timedelta(minutes=30))
    assert len(finmind.requests) == 1
    assert not await covered(repo, ["2025"])


async def test_worker_runs_the_feed_only_with_a_client_and_the_flag(monkeypatch) -> None:
    from quant_signal.settings import Settings
    from quant_signal.workers import sync

    calls: list[dict] = []

    async def spy(*args, **kwargs):
        calls.append(kwargs)

    off = {
        name: False
        for name in (
            "official_events_enabled",
            "holders_tdcc_enabled",
            "holders_foreign_enabled",
            "fundamentals_valuation_enabled",
            "fundamentals_revenue_history_enabled",
            "fundamentals_revenue_early_enabled",
            "fundamentals_financials_enabled",
            "derivatives_enabled",
            "international_enabled",
            "sync_enabled",
        )
    }
    settings = Settings().model_copy(update=off)
    monkeypatch.setattr(sync, "get_settings", lambda: settings)
    monkeypatch.setattr(sync, "refresh_options_history", spy)
    monkeypatch.setattr(sync, "refresh_short_data", lambda *a, **k: asyncio.sleep(0))
    repo = MemoryQuantRepository()
    await sync.run_side_feeds(repo, None, None, None, NOW)  # type: ignore[arg-type]
    assert calls == []
    await sync.run_side_feeds(repo, None, None, None, NOW, None, FakeFinMind())  # type: ignore[arg-type]
    assert calls[0]["history_start"] == date(2019, 1, 2) and calls[0]["request_budget"] == 1


# --- the indicator ----------------------------------------------------------------------

DAYS = [date(2026, 12, 28) + timedelta(days=i) for i in range(12)]
# With a window of 3 the state is bullish when the newest value is above the window mean.
NETS = [0, 1, 2, 3, 1, 0, 5, 6, 2, 9, 10, 1]
CLOSES = [100, 101, 102, 104, 103, 100, 98, 99, 105, 104, 108, 110]
POSITIONS = [(day, net, 0) for day, net in zip(DAYS, NETS, strict=True)]


def test_z_scores_use_the_sample_deviation_and_the_day_itself() -> None:
    scores = z_scores([1, 2, 4, 4, 4, 4], 3)
    assert scores[:2] == [None, None]
    assert scores[2] == pytest.approx((4 - fmean([1, 2, 4])) / stdev([1, 2, 4]))
    assert scores[5] is None  # flat window


def test_state_execution_lag_cost_and_tracking() -> None:
    result = options_tilt(
        POSITIONS,
        dict(zip(DAYS, CLOSES, strict=True)),
        window=3,
        tracking_start=date(2027, 1, 4),
    )
    assert result.ready and result.sessions == 12 and result.sessions_needed == 0
    assert (result.state, result.since, result.sessions_in_state) == ("bearish", DAYS[-1], 1)
    states = [z > 0 for z in z_scores(NETS, 3) if z is not None]
    flips = [a != b for a, b in zip(states[:-1], states[1:], strict=True)]
    assert result.switches_past_year == sum(flips)

    # position over close[d-1] -> close[d] is the state of day d-2; first z on day 2.
    invested = [states[d - 4] for d in range(4, 12)]
    rule, passive, equity = [1.0], [1.0], 1.0
    for k, d in enumerate(range(4, 12)):
        growth = CLOSES[d] / CLOSES[d - 1]
        equity *= growth if invested[k] else 1.0
        if k and invested[k] != invested[k - 1]:
            equity *= 0.999
        rule.append(equity)
        passive.append(passive[-1] * growth)

    def drawdown(curve):
        return round(min(v / max(curve[: i + 1]) - 1 for i, v in enumerate(curve)) * 100, 2)

    comparison = result.comparison
    assert (comparison.start, comparison.end) == (DAYS[4], DAYS[-1])
    assert comparison.rule.max_drawdown_pct == drawdown(rule)
    assert comparison.buy_and_hold.max_drawdown_pct == drawdown(passive)
    assert comparison.rule.annualized_pct == round((rule[-1] ** (250 / 8) - 1) * 100, 2)
    assert comparison.rule.in_market_pct == round(sum(invested) / 8 * 100, 1)
    assert comparison.buy_and_hold.in_market_pct == 100.0

    tracking = result.tracking  # 2027-01-04 is DAYS[7]: from the close of DAYS[6]
    assert (tracking.start, tracking.sessions) == (DAYS[7], 5)
    assert tracking.buy_and_hold_return_pct == round((CLOSES[-1] / CLOSES[6] - 1) * 100, 2)
    assert tracking.rule_return_pct == round((rule[-1] / rule[3] - 1) * 100, 2)
    assert tracking.in_market_pct == round(sum(invested[3:]) / 5 * 100, 1)
    assert [p.date for p in result.series] == DAYS[2:]


def test_days_without_an_index_close_are_skipped_by_the_rule() -> None:
    closes = {day: c for day, c in zip(DAYS, CLOSES, strict=True) if day != DAYS[-1]}
    result = options_tilt(POSITIONS, closes, window=3)
    assert result.as_of == DAYS[-1] and result.index_close is None and result.latest.z is not None
    assert result.comparison.end == DAYS[-2]


def test_a_missing_close_in_the_middle_does_not_delay_the_signal() -> None:
    states = [None if z is None else ("bullish" if z > 0 else "bearish") for z in z_scores(NETS, 3)]
    closes = {day: c for day, c in zip(DAYS, CLOSES, strict=True) if day != DAYS[6]}
    steps = {s.date: s for s in tilt._steps(tilt._sessions(POSITIONS, states, closes))}
    assert DAYS[6] not in steps
    # close[5] -> close[7] was entered at close[5], knowing the reading of day 4
    assert steps[DAYS[7]].invested == (states[4] == "bullish")
    assert steps[DAYS[7]].growth == CLOSES[7] / CLOSES[5]
    # close[7] -> close[8] was entered at close[7]: the reading of day 6 was out by then
    assert steps[DAYS[8]].invested == (states[6] == "bullish")
    assert states[6] != states[5]  # the stale reading would have given the other position


def test_a_day_without_a_reading_keeps_the_last_one() -> None:
    states = [None if z is None else ("bullish" if z > 0 else "bearish") for z in z_scores(NETS, 3)]
    kept = [i for i in range(12) if i != 6]
    steps = {
        s.date: s
        for s in tilt._steps(
            tilt._sessions(
                [POSITIONS[i] for i in kept],
                [states[i] for i in kept],
                dict(zip(DAYS, CLOSES, strict=True)),
            )
        )
    }
    assert steps[DAYS[8]].invested == (states[5] == "bullish")
    assert steps[DAYS[9]].invested == (states[7] == "bullish")


def test_a_hole_in_the_history_is_not_bridged() -> None:
    old = [(date(2026, 6, 1) + timedelta(days=i), 5 * (i % 3), 0) for i in range(10)]
    result = options_tilt(old + POSITIONS, dict(zip(DAYS, CLOSES, strict=True)), window=3)
    assert (result.sessions, result.history_start) == (12, DAYS[0])
    assert result.series[0].date == DAYS[2]  # no reading borrows values from before the hole
    assert options_tilt(old + POSITIONS[:2], {}, window=3).ready is False


def test_not_ready_and_empty() -> None:
    short = options_tilt(POSITIONS[:2], {}, window=3)
    assert not short.ready and short.sessions_needed == 1 and short.latest.z is None
    assert short.state is None and short.comparison is None and short.tracking is None
    assert short.series == [] and short.as_of == DAYS[1]
    empty = options_tilt([], {})
    assert empty.as_of is None and empty.sessions_needed == 250 and empty.latest is None


# --- service and route ------------------------------------------------------------------


async def seeded_repo(count: int = 262) -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    days = recent_sessions(date(2026, 12, 31), count)
    rows: list[OptionsInstitutionalDay] = []
    for i, day in enumerate(days):
        for row in src.parse_options_institutional(payload(full_day(day))):
            buy = 1000 + (i * 37) % 101 if row.call_put == "CALL" else 500 + (i * 53) % 89
            rows.append(
                row.model_copy(update={"buy_oi_value_ntd_k": buy, "sell_oi_value_ntd_k": 400})
            )
    await repo.upsert_options_institutional(rows)
    await repo.save_index_closes(
        [
            IndexClose(
                market="TW",
                trading_date=day,
                close=20000 + (i * 29) % 211,
                source="twse_official",
                available_at=taifex.available_at(day),
            )
            for i, day in enumerate(days)
        ]
    )
    return repo


async def test_service_nets_call_minus_put_of_foreign_rows_visible_now() -> None:
    repo = await seeded_repo(3)
    last = recent_sessions(date(2026, 12, 31), 1)[0]
    result = await OptionsTiltService(repo).get(now=at(last, 12))  # before 18:00
    assert result.sessions == 2 and result.as_of < last
    call, put = 1000 + 37 - 400, 500 + 53 - 400
    assert result.latest.call_net_value_ntd_k == call
    assert result.latest.put_net_value_ntd_k == put
    assert result.latest.net_value_ntd_k == call - put


async def test_route_returns_the_model() -> None:
    repo = await seeded_repo()

    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    try:
        with TestClient(app) as client:
            found = client.get("/api/v1/market/options-tilt")
    finally:
        app.dependency_overrides.clear()
    assert found.status_code == 200, found.text
    body = found.json()
    assert body["ready"] and body["sessions"] == 262 and len(body["series"]) == 13
    assert body["comparison"] and body["tracking"] is None
    shown = {**body, "series": body["series"][-2:]}
    print("EXAMPLE", json.dumps(shown, ensure_ascii=False))
