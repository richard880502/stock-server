from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx

from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.tpex import TpexProvider
from quant_signal.infrastructure.providers.twse import TwseProvider

NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)

EVENTS = [
    (date(2003, 5, 5), "1341"),
    (date(2003, 8, 20), "1341"),
    (date(2010, 7, 1), "2330"),
    (date(2010, 7, 2), "1341"),
    (date(2024, 12, 31), "1341"),
    (date(2025, 1, 1), "1341"),
    (date(2026, 3, 18), "1341"),
    (date(2026, 11, 30), "1341"),
]


def _twse_row(day: date, code: str) -> list[str]:
    roc = f"{day.year - 1911}年{day.month:02d}月{day.day:02d}日"
    return [roc, code, "n", "100.00", "95.00", "5", "息"]


def _tpex_row(day: date, code: str) -> list[str]:
    roc = f"{day.year - 1911}/{day.month:02d}/{day.day:02d}"
    return [roc, code, "n", "100.00", "95.00", "0", "11", "11", "除息"]


def _twse_payload(start: date, end: date) -> dict[str, Any]:
    return {"stat": "OK", "data": [_twse_row(d, c) for d, c in EVENTS if start <= d <= end]}


def _tpex_payload(start: date, end: date) -> dict[str, Any]:
    rows = [_tpex_row(d, c) for d, c in EVENTS if start <= d <= end]
    return {"stat": "ok", "tables": [{"data": rows}]}


def _handler(
    calls: list[tuple[date, date]],
    fmt: str,
    payload: Callable[[date, date], dict[str, Any]],
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        start = datetime.strptime(params["startDate"], fmt).date()
        end = datetime.strptime(params["endDate"], fmt).date()
        calls.append((start, end))
        return httpx.Response(200, json=payload(start, end))

    return handler


def _twse(calls: list[tuple[date, date]]) -> TwseProvider:
    client = httpx.AsyncClient(
        base_url="https://www.twse.com.tw",
        transport=httpx.MockTransport(_handler(calls, "%Y%m%d", _twse_payload)),
    )
    return TwseProvider(client=client, request_interval_seconds=0, clock=lambda: NOW)


def _tpex(calls: list[tuple[date, date]]) -> TpexProvider:
    client = httpx.AsyncClient(
        base_url="https://www.tpex.org.tw",
        transport=httpx.MockTransport(_handler(calls, "%Y/%m/%d", _tpex_payload)),
    )
    return TpexProvider(client=client, request_interval_seconds=0, clock=lambda: NOW)


def test_twse_long_range_is_split_into_full_calendar_years() -> None:
    calls: list[tuple[date, date]] = []
    provider = _twse(calls)

    asyncio.run(
        provider.fetch_corporate_actions(
            "1341.TW", start=date(2003, 5, 5), end=date(2026, 12, 1)
        )
    )

    assert len(calls) == 2026 - 2003 + 1
    assert calls[0] == (date(2003, 1, 1), date(2003, 12, 31))
    assert calls[-2] == (date(2025, 1, 1), date(2025, 12, 31))
    assert calls[-1] == (date(2026, 1, 1), date(2026, 12, 1))
    assert all(s.year == e.year for s, e in calls)


def test_twse_second_stock_only_requests_current_year() -> None:
    calls: list[tuple[date, date]] = []
    provider = _twse(calls)
    asyncio.run(
        provider.fetch_corporate_actions(
            "1341.TW", start=date(2003, 5, 5), end=date(2026, 12, 1)
        )
    )
    calls.clear()

    other = asyncio.run(
        provider.fetch_corporate_actions(
            "2330.TW", start=date(2003, 5, 5), end=date(2026, 12, 1)
        )
    )

    assert calls == [(date(2026, 1, 1), date(2026, 12, 1))]
    assert [a.ex_date for a in other] == [date(2010, 7, 1)]


def test_twse_results_match_single_request_with_edge_filtering() -> None:
    calls: list[tuple[date, date]] = []
    provider = _twse(calls)
    start, end = date(2003, 8, 20), date(2026, 3, 18)

    actions = asyncio.run(provider.fetch_corporate_actions("1341.TW", start=start, end=end))

    expected = TwseProvider.parse_corporate_actions(_twse_payload(start, end), "1341.TW")
    assert actions == expected
    assert [a.ex_date for a in actions] == [
        date(2003, 8, 20),
        date(2010, 7, 2),
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2026, 3, 18),
    ]


def test_tpex_long_range_is_split_and_cached() -> None:
    calls: list[tuple[date, date]] = []
    provider = _tpex(calls)
    start, end = date(2008, 1, 1), date(2026, 12, 1)

    actions = asyncio.run(provider.fetch_corporate_actions("1341.TWO", start=start, end=end))

    assert len(calls) == 2026 - 2008 + 1
    assert calls[0] == (date(2008, 1, 1), date(2008, 12, 31))
    assert calls[-1] == (date(2026, 1, 1), date(2026, 12, 1))
    assert [a.ex_date for a in actions] == [
        date(2010, 7, 2),
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2026, 3, 18),
        date(2026, 11, 30),
    ]
    calls.clear()
    asyncio.run(provider.fetch_corporate_actions("2330.TWO", start=start, end=end))
    assert calls == [(date(2026, 1, 1), date(2026, 12, 1))]


def test_a_recent_range_asks_only_for_that_range() -> None:
    # A stock with stored history only needs this month: no whole-year request.
    calls: list[tuple[date, date]] = []
    provider = _twse(calls)

    asyncio.run(
        provider.fetch_corporate_actions("1341.TW", start=date(2026, 11, 1), end=date(2026, 12, 1))
    )

    assert calls == [(date(2026, 11, 1), date(2026, 12, 1))]


def test_an_error_answer_for_a_past_year_is_not_cached() -> None:
    calls: list[tuple[date, date]] = []
    answers = iter([{"stat": "很抱歉，查詢失敗"}])

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        start = datetime.strptime(params["startDate"], "%Y%m%d").date()
        end = datetime.strptime(params["endDate"], "%Y%m%d").date()
        calls.append((start, end))
        return httpx.Response(200, json=next(answers, None) or _twse_payload(start, end))

    client = httpx.AsyncClient(
        base_url="https://www.twse.com.tw", transport=httpx.MockTransport(handler)
    )
    provider = TwseProvider(client=client, request_interval_seconds=0, clock=lambda: NOW)
    year = (date(2025, 1, 1), date(2025, 12, 31))

    first = asyncio.run(provider.fetch_corporate_actions("1341.TW", start=year[0], end=year[1]))
    second = asyncio.run(provider.fetch_corporate_actions("1341.TW", start=year[0], end=year[1]))

    assert first == []  # the error page carried no events
    assert calls == [year, year]  # asked again instead of trusting the error
    assert [a.ex_date for a in second] == [date(2025, 1, 1)]


def test_stored_finished_years_survive_a_restart() -> None:
    start, end = date(2003, 5, 5), date(2026, 12, 1)
    for build, symbol in ((_twse, "1341.TW"), (_tpex, "1341.TWO")):
        store = MemoryQuantRepository()
        calls: list[tuple[date, date]] = []
        first = asyncio.run(
            build(calls).fetch_corporate_actions(symbol, start=start, end=end, store=store)
        )
        # Years without any event are not persisted (an empty answer may be a glitch).
        assert {year for _, year in store.corporate_action_reports} == {
            day.year for day, _ in EVENTS if day.year < NOW.year
        }
        calls.clear()

        again = asyncio.run(
            build(calls).fetch_corporate_actions(symbol, start=start, end=end, store=store)
        )

        assert again == first
        stored = {year for _, year in store.corporate_action_reports}
        assert not {s.year for s, _ in calls} & stored
        assert calls[-1] == (date(2026, 1, 1), end)


def test_current_year_is_never_stored() -> None:
    store = MemoryQuantRepository()
    asyncio.run(
        _twse([]).fetch_corporate_actions(
            "1341.TW", start=date(2026, 1, 1), end=date(2026, 12, 1), store=store
        )
    )
    assert store.corporate_action_reports == {}
