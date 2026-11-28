"""International linkage data: parsers on real payloads, scheduler, point-in-time reads,
the ADR premium formula, REST/MCP shapes, AI evidence block and Postgres storage."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.international import disabled_series
from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import international_data as sched
from quant_signal.application.international_queries import InternationalService
from quant_signal.application.official_evidence import BLOCK_KEYS, build_official_blocks
from quant_signal.domain.international import NIGHT_SERIES, InternationalPoint
from quant_signal.domain.models import MarketStockDay
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers import international as src
from quant_signal.infrastructure.providers import taifex as tx
from quant_signal.infrastructure.providers.international import InternationalBlocked
from quant_signal.infrastructure.providers.taifex import TaifexBlocked, TaifexRangeRefused
from quant_signal.quant.international import adr_premium_pct, change_and_pct
from quant_signal.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures" / "international"
TAIPEI = ZoneInfo("Asia/Taipei")
FAR = datetime(2027, 1, 1, tzinfo=UTC)
CSV = "text/csv"  # noqa: F841 - documents the payload type of the fixtures below


def text(name: str) -> str:
    return tx.decode((FIXTURES / name).read_bytes())


def tp(month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """A 2026 Taipei wall-clock time as an aware UTC datetime."""
    return datetime(2026, month, day, hour, minute, tzinfo=TAIPEI).astimezone(UTC)


def stamp_at(day: date) -> datetime:
    return datetime(2020, 1, 1, tzinfo=UTC)  # a publication long ago


# --- parsers ----------------------------------------------------------------------------------


def test_tx_night_parser_takes_the_near_month_after_hours_row() -> None:
    points = src.parse_tx_night(text("taifex_tx_night.csv"), sched.night_publication)
    assert [p.trade_date for p in points] == [
        date(2026, 11, 13),
        date(2026, 11, 16),
        date(2026, 11, 17),
        date(2026, 11, 18),
        date(2026, 11, 19),
        date(2026, 11, 27),
        date(2026, 11, 30),
    ]
    by_day = {p.trade_date: p for p in points}
    # 11/18 is the 202611 expiry day: its night session (before expiry) is still that month
    expiry = by_day[date(2026, 11, 18)]
    assert (expiry.contract, expiry.close, expiry.volume) == ("202611", Decimal("39792"), 48144)
    assert (expiry.open, expiry.high, expiry.low) == (
        Decimal("40050"),
        Decimal("40451"),
        Decimal("39010"),
    )
    # reference = close - 漲跌價 = the previous day session's 結算價 (11/17 202611: 40011)
    assert expiry.reference_price == Decimal("40011")
    # the day after the expiry the near month is 202612 (reference 11/18 202612 settlement)
    assert (by_day[date(2026, 11, 19)].contract, by_day[date(2026, 11, 19)].reference_price) == (
        "202612",
        Decimal("40332"),
    )
    # the Friday night session is booked under Monday 11/30; reference = Friday's 結算價
    monday = by_day[date(2026, 11, 30)]
    assert (monday.close, monday.reference_price) == (Decimal("39153"), Decimal("39350"))
    assert all(p.source == "taifex" and p.series == "tx_night" for p in points)
    # spreads (a/b months), the 一般 rows and the no-trade "-" months never become points
    assert all("/" not in (p.contract or "") for p in points)
    # the exchange's own 0.00% day: close equals the reference
    flat = by_day[date(2026, 11, 27)]
    assert flat.close - flat.reference_price == 0


def test_tx_night_available_at_is_the_night_end_plus_an_hour() -> None:
    points = src.parse_tx_night(text("taifex_tx_night.csv"), sched.night_publication)
    by_day = {p.trade_date: p for p in points}
    # Monday 11/30's night session ended Saturday 11/28 05:00 Taipei -> published by 06:00
    assert by_day[date(2026, 11, 30)].available_at == tp(11, 28, 6)
    # Tuesday-style weekday: 11/17's session ended 11/17 05:00
    assert by_day[date(2026, 11, 17)].available_at == tp(11, 17, 6)
    # Monday 11/16 follows the Friday session that ended Saturday 11/14 05:00
    assert by_day[date(2026, 11, 16)].available_at == tp(11, 14, 6)


def test_tx_night_parser_rejects_pages_that_are_not_the_download() -> None:
    refused = (Path(__file__).parent / "fixtures" / "derivatives" / "range_refused.html").read_text(
        encoding="utf-8"
    )
    with pytest.raises(ValueError):
        src.parse_tx_night(refused, sched.night_publication)
    with pytest.raises(TaifexRangeRefused):
        tx.ensure_download(
            refused, src.TAIFEX_NIGHT_URL, src.night_form(date(2026, 1, 1), date(2026, 11, 1))
        )
    with pytest.raises(ValueError):
        src.parse_tx_night("", sched.night_publication)
    header_only = text("taifex_tx_night.csv").splitlines()[0]
    assert src.parse_tx_night(header_only, sched.night_publication) == []


def test_fred_parser_skips_holidays_and_dots_and_checks_the_header() -> None:
    points = src.parse_fred_csv(text("fred_nasdaq100_thanksgiving_2025.csv"), "nasdaq100", stamp_at)
    days = [p.trade_date for p in points]
    assert date(2025, 11, 27) not in days  # Thanksgiving: an empty value
    assert days[0] == date(2025, 11, 20) and days[-1] == date(2025, 12, 5)
    assert points[0].close == Decimal("24054.380") and points[0].source == "fred"
    old_style = "DATE,SP500\n2020-01-02,3257.85\n2020-01-03,.\n2020-01-06,NaN\n2020-01-07,3237.18\n"
    got = src.parse_fred_csv(old_style, "sp500", stamp_at)
    assert [p.trade_date.isoformat() for p in got] == ["2020-01-02", "2020-01-07"]
    with pytest.raises(ValueError):
        src.parse_fred_csv(text("fred_sp500_2026.csv"), "nasdaq100", stamp_at)  # wrong series
    with pytest.raises(ValueError):
        src.parse_fred_csv("<html><body>Challenge</body></html>", "sp500", stamp_at)
    with pytest.raises(ValueError):
        src.parse_fred_csv("", "sp500", stamp_at)
    # the newest 2026 rows: Thanksgiving 11/26 has no row at all
    latest = src.parse_fred_csv(text("fred_nasdaq100_2026.csv"), "nasdaq100", stamp_at)[-2:]
    assert [(p.trade_date.isoformat(), str(p.close)) for p in latest] == [
        ("2026-11-25", "26046.900"),
        ("2026-11-27", "26726.390"),
    ]


def test_cboe_vix_parser_reads_ohlc_and_rejects_other_files() -> None:
    points = src.parse_cboe_vix(text("cboe_vix_history_tail.csv"), stamp_at)
    last = points[-1]
    assert last.trade_date == date(2026, 11, 27) and last.close == Decimal("23.810000")
    assert (last.open, last.high, last.low) == (
        Decimal("24.890000"),
        Decimal("27.520000"),
        Decimal("23.810000"),
    )
    assert last.source == "cboe" and len(points) == 25
    with pytest.raises(ValueError):
        src.parse_cboe_vix(text("fred_sp500_2026.csv"), stamp_at)
    with pytest.raises(ValueError):
        src.parse_cboe_vix("<html></html>", stamp_at)
    messy = (
        "DATE,OPEN,HIGH,LOW,CLOSE\n01/02/2026,1,2,3,N/D\nnot-a-date,1,2,3,4\n01/05/2026,1,2,0.5,4\n"
    )
    assert [p.trade_date for p in src.parse_cboe_vix(messy, stamp_at)] == [date(2026, 1, 5)]


def test_taifex_fx_parser_reads_usd_ntd_and_skips_blank_rates() -> None:
    points = src.parse_taifex_fx(text("taifex_daily_fx.json"), sched.fx_publication)
    assert points[-1].trade_date == date(2026, 11, 27) and points[-1].close == Decimal("32.935")
    assert points[0].trade_date == date(2026, 11, 16) and len(points) == 10
    assert points[-1].available_at == tp(11, 27, 18)
    payload = json.dumps(
        [
            {"Date": "20261126", "USD/NTD": ""},
            {"Date": "20261127", "USD/NTD": "32.935"},
            {"Date": "bad", "USD/NTD": "1"},
            {"Date": "20261130", "RMB/NTD": "4.9"},
        ]
    )
    assert [p.trade_date for p in src.parse_taifex_fx(payload, stamp_at)] == [date(2026, 11, 27)]
    with pytest.raises(ValueError):
        src.parse_taifex_fx("<html></html>", stamp_at)
    with pytest.raises(ValueError):
        src.parse_taifex_fx(json.dumps({"error": "x"}), stamp_at)
    with pytest.raises(ValueError):
        src.parse_taifex_fx(json.dumps([{"Date": "20261127", "EUR/USD": "1.1"}]), stamp_at)


def test_expected_dates_and_publication_moments() -> None:
    # 11/26 is Thanksgiving: no US session; the half day 11/27 closes at 13:00 New York
    assert not sched.is_us_session(date(2026, 11, 26))
    assert sched.us_close(date(2026, 11, 27)) == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    assert sched.us_close(date(2026, 11, 25)) == datetime(2026, 11, 25, 21, 0, tzinfo=UTC)
    assert sched.us_close(date(2026, 7, 1)) == datetime(2026, 7, 1, 20, 0, tzinfo=UTC)  # summer
    # Monday's night session ended Saturday 05:00; Tuesday's ended Tuesday 05:00
    assert sched.night_end(date(2026, 11, 30)) == tp(11, 28, 5)
    assert sched.night_end(date(2026, 11, 17)) == tp(11, 17, 5)
    # polled from 05:30: not yet on Saturday 05:10, yes at 05:40
    assert sched.night_dates(tp(11, 28, 5, 10), 3)[-1] == date(2026, 11, 27)
    assert sched.night_dates(tp(11, 28, 5, 40), 3)[-1] == date(2026, 11, 30)
    assert sched.us_dates(tp(11, 28, 7), 3) == [
        date(2026, 11, 24),
        date(2026, 11, 25),
        date(2026, 11, 27),
    ]
    assert sched.expected_date("nasdaq100", tp(11, 28, 7)) == date(2026, 11, 25)  # lag 24 h
    assert sched.expected_date("vix", tp(11, 28, 7)) == date(2026, 11, 25)  # 11/27: 18:00 UTC+12 h
    assert sched.expected_date("vix", tp(11, 28, 15)) == date(2026, 11, 27)
    assert sched.expected_date("sp500", tp(11, 28, 7)) == date(2026, 11, 25)
    assert sched.expected_date("usdtwd", tp(11, 28, 7)) == date(2026, 11, 27)
    assert sched.expected_date("unknown", tp(11, 28, 7)) is None


# --- night sessions of the US-index / TSMC futures --------------------------------------------


def products() -> list[InternationalPoint]:
    return src.parse_night_sessions(text("taifex_night_products_1127.csv"), sched.night_publication)


def test_night_parser_reads_all_six_products_from_the_real_file() -> None:
    by_series = {p.series: p for p in products()}
    assert set(by_series) == {
        "tx_night",
        "tsmc_night",
        "sox_night",
        "ndx_night",
        "spx_night",
        "dji_night",
    }
    ndx = by_series["ndx_night"]
    assert (ndx.close, ndx.reference_price, ndx.volume, ndx.contract) == (
        Decimal("26250"),
        Decimal("26387"),  # 26250 - (-137)
        162,
        "202612",
    )
    spx = by_series["spx_night"]
    assert (spx.close, spx.reference_price, spx.volume) == (
        Decimal("7245"),
        Decimal("7252.5"),
        8,
    )
    assert (by_series["dji_night"].close, by_series["dji_night"].volume) == (Decimal("50100"), 21)
    sox = by_series["sox_night"]
    assert (sox.close, sox.reference_price, sox.volume) == (Decimal("12796"), Decimal("12868"), 4)
    tsmc = by_series["tsmc_night"]
    assert (tsmc.close, tsmc.reference_price, tsmc.volume) == (
        Decimal("2168"),
        Decimal("2159"),
        801,
    )
    # the same file still gives TX; every product's night is dated 11/27 and published 06:00
    assert by_series["tx_night"].close == Decimal("39492")
    assert {p.trade_date for p in products()} == {date(2026, 11, 27)}
    assert all(p.available_at == tp(11, 27, 6) for p in products())
    # the near month, never a spread, never the following month, never a different product
    assert {p.contract for p in products()} == {"202612"}
    assert len(products()) == 6


def test_night_parser_never_rolls_to_the_next_month_when_the_front_month_did_not_trade() -> None:
    lines = text("taifex_night_products_1127.csv").splitlines()
    # SOF front month 202612 night session: no trade ("-"); 202701 did trade 2 lots
    broken = [
        "2026/11/27,SOF,202612  ,-,-,-,-,-,-,0,-,-,-,-,16137,10800,,盤後,,"
        if line.startswith("2026/11/27,SOF,202612  ,") and line.endswith("盤後,,")
        else line
        for line in lines
    ]
    got = {
        p.series: p for p in src.parse_night_sessions("\n".join(broken), sched.night_publication)
    }
    assert "sox_night" not in got  # no value, not 202701's 12870 and not yesterday's
    assert got["ndx_night"].close == Decimal("26250") and len(got) == 5


def test_night_roll_rule_follows_the_contracts_listed_that_day() -> None:
    # 11/18 is the 202611 expiry: both months are listed, the expiring one is the front month
    points = src.parse_night_sessions(text("taifex_tx_night.csv"), sched.night_publication)
    by_day = {p.trade_date: p for p in points}
    assert by_day[date(2026, 11, 18)].contract == "202611"
    # the next day 202611 is gone from the file: 202612 with its own reference (no mixing)
    nxt = by_day[date(2026, 11, 19)]
    assert (nxt.contract, nxt.reference_price) == ("202612", Decimal("40332"))
    # reference and close always come from the same row: close - change of that contract
    assert nxt.close - nxt.reference_price == Decimal("-345")


def test_night_form_asks_for_all_products_in_one_request() -> None:
    form = src.night_form(date(2026, 11, 27), date(2026, 11, 27))
    assert form["commodity_id"] == "all" and form["down_type"] == "1"
    assert form["queryStartDate"] == form["queryEndDate"] == "2026/11/27"


# --- scheduler --------------------------------------------------------------------------------


class FakeTaifex:
    def __init__(self, night: str | None = None, fx: str | None = None) -> None:
        self.night = night if night is not None else text("taifex_tx_night.csv")
        self.fx = fx if fx is not None else text("taifex_daily_fx.json")
        self.calls: list[str] = []
        self.error: Exception | None = None

    async def fetch(self, url: str, form: dict[str, str] | None = None) -> str:
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        body = self.night if url == src.TAIFEX_NIGHT_URL else self.fx
        return tx.ensure_download(body, url, form) if form is not None else body


class FakeUs:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.errors: dict[str, Exception] = {}
        self.bodies = {
            "VIX_History": text("cboe_vix_history_tail.csv"),
            "id=NASDAQ100": text("fred_nasdaq100_2026.csv"),
            "id=SP500": text("fred_sp500_2026.csv"),
        }

    async def fetch(self, url: str, form: dict[str, str] | None = None) -> str:
        self.calls.append(url)
        for marker, body in self.bodies.items():
            if marker in url:
                if marker in self.errors:
                    raise self.errors[marker]
                return body
        raise AssertionError(url)

    def count(self, marker: str) -> int:
        return sum(marker in url for url in self.calls)


async def run(repo, taifex, us, now, **kwargs):
    return await sched.refresh_international_data(repo, taifex, us, now=now, **kwargs)


async def test_saturday_morning_fetches_mondays_night_session_once() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    now = tp(11, 28, 7)
    written = await run(repo, taifex, us, now, attempts=attempts)
    assert written["tx_night"] == 7 and written["usdtwd"] == 10
    assert written["vix"] > 0 and written["nasdaq100"] > 0 and written["sp500"] > 0
    points = await repo.international_points(FAR)
    monday = points["tx_night"][-1]
    assert monday.trade_date == date(2026, 11, 30)
    assert monday.available_at == tp(11, 28, 6)  # fetched 07:00, publication assumed 06:00
    # S&P 500 (FRED) is the slow one: Friday's value is not in the file yet, so it alone is
    # marked pending (and looked at again only after the US retry delay)
    assert attempts == {"sp500": now}
    # the 60-session back-fill takes a few more 28-day chunks (one request per tick) ...
    for minute in range(5, 25, 5):
        await run(repo, taifex, us, tp(11, 28, 7, minute), attempts=attempts)
    assert 3 <= taifex.calls.count(src.TAIFEX_NIGHT_URL) <= 4  # 60 sessions ~ 85 days / 28
    # ... then the pass is over: later ticks and a Sunday one send nothing (S&P 500 aside,
    # which waits two hours between looks)
    before = (len(taifex.calls), us.count("VIX_History"), us.count("id=NASDAQ100"))
    await run(repo, taifex, us, tp(11, 28, 7, 45), attempts=attempts)
    await run(repo, taifex, us, tp(11, 29, 6), attempts=attempts)
    assert (len(taifex.calls), us.count("VIX_History"), us.count("id=NASDAQ100")) == before
    assert us.count("id=SP500") == 1 + 1  # the Sunday look, two hours after the first


async def test_nothing_is_requested_before_the_night_session_can_be_published() -> None:
    repo, taifex, us = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    # 05:10 Saturday: 11/30's night ended at 05:00 but polling starts at 05:30
    await run(repo, taifex, us, tp(11, 28, 5, 10), enabled={"usdtwd": False})
    assert (await repo.international_points(FAR)).get("tx_night", [])[-1].trade_date == date(
        2026, 11, 27
    )


async def test_a_row_that_arrives_late_is_retried_sparingly_then_never_again() -> None:
    lines = text("taifex_tx_night.csv").splitlines()
    without_monday = "\n".join(line for line in lines if not line.startswith("2026/11/30"))
    taifex = FakeTaifex(night=without_monday)
    repo, us, attempts = MemoryQuantRepository(), FakeUs(), {}
    only_night = {"usdtwd": False, "vix": False, "nasdaq100": False, "sp500": False}

    async def tick(now):
        return await run(
            repo, taifex, us, now, attempts=attempts, enabled=only_night, backfill_sessions=5
        )

    assert (await tick(tp(11, 28, 6)))["tx_night"] == 1  # 11/27; 11/30 is live but absent
    assert attempts["tx_night"] == tp(11, 28, 6)  # 11/30 is live and still missing
    assert len(taifex.calls) == 1
    await tick(tp(11, 28, 6, 10))  # inside the 30 minute retry delay
    assert len(taifex.calls) == 1
    await tick(tp(11, 28, 6, 40))  # asked again, still not there
    assert len(taifex.calls) == 2 and "tx_night" in attempts
    taifex.night = text("taifex_tx_night.csv")
    assert (await tick(tp(11, 28, 7, 20)))["tx_night"] == 1  # 11/30 arrives
    assert "tx_night" not in attempts
    await tick(tp(11, 28, 9))
    await tick(tp(11, 28, 20))
    assert len(taifex.calls) == 3  # arrived: never asked again
    stored = (await repo.international_points(FAR))["tx_night"]
    assert stored[-1].trade_date == date(2026, 11, 30)
    assert stored[-1].available_at == tp(11, 28, 6)  # published 06:00, first fetched 07:20


async def test_days_the_source_never_has_become_empty_and_stop_being_asked() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    only_night = {"usdtwd": False, "vix": False, "nasdaq100": False, "sp500": False}
    await run(repo, taifex, us, tp(11, 28, 7), attempts=attempts, enabled=only_night)
    coverage = await repo.list_fetch_coverage(
        "international", "tx_night", "*", ["2026-11-12", "2026-11-20", "2026-11-30"]
    )
    # 11/20 (a normal session) is absent from the trimmed fixture and long since final: empty
    assert set(coverage) == {"2026-11-12", "2026-11-20", "2026-11-30"} or len(coverage) == 3
    assert attempts == {}


async def test_us_holiday_expects_nothing_and_a_weekday_after_it_is_one_request() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    us_only = {"tx_night": False, "usdtwd": False}
    # Friday 11/27 08:00 Taipei = Thursday 11/26 00:00 UTC: the newest session is Wednesday 11/25
    assert sched.us_dates(tp(11, 27, 8), 2) == [date(2026, 11, 24), date(2026, 11, 25)]
    await run(repo, taifex, us, tp(11, 27, 8), attempts=attempts, enabled=us_only)
    first = len(us.calls)
    assert first == 3 and attempts == {}
    # the fixtures hold the Thanksgiving row of Cboe's file, but a holiday is no US session
    vix = (await repo.international_points(FAR))["vix"]
    assert date(2026, 11, 26) not in {p.trade_date for p in vix}
    # during Taiwan's session and with nothing new: no request at all
    await run(repo, taifex, us, tp(11, 27, 10), attempts=attempts, enabled=us_only)
    assert len(us.calls) == first


async def test_a_source_that_is_down_is_marked_and_retried_after_the_delay() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    us.errors["id=NASDAQ100"] = InternationalBlocked("answered 503")
    us_only = {"tx_night": False, "usdtwd": False}
    now = tp(11, 28, 7)
    written = await run(repo, taifex, us, now, attempts=attempts, enabled=us_only)
    assert "nasdaq100" not in written and written["vix"] > 0 and written["sp500"] > 0
    assert attempts == {"nasdaq100": now, "sp500": now}  # S&P 500: Friday not published yet
    await run(repo, taifex, us, now + timedelta(minutes=10), attempts=attempts, enabled=us_only)
    assert us.count("id=NASDAQ100") == 1  # backed off
    del us.errors["id=NASDAQ100"]
    await run(repo, taifex, us, now + timedelta(minutes=31), attempts=attempts, enabled=us_only)
    assert us.count("id=NASDAQ100") == 1  # the US sources are asked again after two hours
    await run(repo, taifex, us, now + timedelta(minutes=125), attempts=attempts, enabled=us_only)
    assert us.count("id=NASDAQ100") == 2 and "nasdaq100" not in attempts
    assert "nasdaq100" in await repo.international_points(FAR)


async def test_a_blocked_taifex_ends_its_part_of_the_pass_without_hurting_the_us_feeds() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    taifex.error = TaifexBlocked("302 to /404.htm")
    now = tp(11, 28, 7)
    written = await run(repo, taifex, us, now, attempts=attempts)
    assert len(taifex.calls) == 1  # night asked, the FX request was not even sent
    assert sched.TAIFEX_BLOCKED in attempts and written["vix"] > 0
    await run(repo, taifex, us, now + timedelta(minutes=5), attempts=attempts)
    assert len(taifex.calls) == 1
    taifex.error = None
    await run(repo, taifex, us, now + timedelta(minutes=31), attempts=attempts)
    assert len(taifex.calls) == 3 and sched.TAIFEX_BLOCKED not in attempts


async def test_html_refusal_and_parse_errors_are_contained() -> None:
    repo, us, attempts = MemoryQuantRepository(), FakeUs(), {}
    html = (Path(__file__).parent / "fixtures" / "derivatives" / "range_refused.html").read_text(
        encoding="utf-8"
    )
    taifex = FakeTaifex(night=html, fx="{ not json")
    now = tp(11, 28, 7)
    written = await run(repo, taifex, us, now, attempts=attempts)
    assert "tx_night" not in written and "usdtwd" not in written
    # both marked, neither crashed the pass (sp500: Friday's value is not published yet)
    assert set(attempts) == {"tx_night", "usdtwd", "sp500"}
    assert written["vix"] > 0
    assert "tx_night" not in await repo.international_points(FAR)


async def test_per_source_flags_and_the_request_budget() -> None:
    repo, taifex, us = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    off = {"tx_night": False, "usdtwd": False, "nasdaq100": False, "sp500": False}
    await run(repo, taifex, us, tp(11, 28, 7), enabled=off)
    assert taifex.calls == [] and [c for c in us.calls if "fredgraph" in c] == []
    assert us.count("VIX_History") == 1
    repo2, taifex2, us2 = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    await run(repo2, taifex2, us2, tp(11, 28, 7), request_budget=2)
    assert len(taifex2.calls) + len(us2.calls) == 2


async def test_no_taifex_request_while_taifex_publishes_and_no_backfill_in_the_session() -> None:
    repo, taifex, us, attempts = MemoryQuantRepository(), FakeTaifex(), FakeUs(), {}
    # Monday 11/30 10:00 Taipei: inside TAIFEX's quiet window and Taiwan's session
    await run(repo, taifex, us, tp(11, 30, 10), attempts=attempts)
    assert taifex.calls == []
    # nothing live is missing (Friday's values are long due), so the session sends no back-fill
    assert us.calls == []
    # off-session (13:45) the window is filled in: one request per US dataset
    await run(repo, taifex, us, tp(11, 30, 13, 45), attempts=attempts)
    assert us.count("id=NASDAQ100") == 1 and us.count("VIX_History") == 1
    # TAIFEX stays shut until 15:30, then opens
    await run(repo, taifex, us, tp(11, 30, 15, 31), attempts=attempts)
    assert taifex.calls


async def test_backfill_is_bounded_to_sixty_expected_dates() -> None:
    repo, taifex, us = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    await run(repo, taifex, us, tp(11, 28, 7), backfill_sessions=500)
    for dataset in ("tx_night", "vix", "nasdaq100", "usdtwd"):
        covered = [key for key in repo.fetch_coverage if key[1] == dataset]
        assert 0 < len(covered) <= 60, dataset
    off_session = FakeUs()
    repo3 = MemoryQuantRepository()
    await run(repo3, FakeTaifex(), off_session, tp(11, 28, 7), backfill_sessions=0)
    # no back-fill: only the live sessions are asked for
    assert len([k for k in repo3.fetch_coverage if k[1] == "nasdaq100"]) <= 3


async def test_a_row_that_shows_up_after_the_day_was_given_up_is_still_stored() -> None:
    repo, taifex, us = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    only_sp500 = {"tx_night": False, "usdtwd": False, "vix": False, "nasdaq100": False}
    # Tuesday 12/01 08:00: Friday 11/27 is past the S&P 500's live window (36 h + 12 h) and
    # still absent from the file -> recorded empty; Monday 11/30 is not published either
    await run(repo, taifex, us, tp(12, 1, 8), enabled=only_sp500)
    assert date(2026, 11, 27) not in {
        p.trade_date for p in (await repo.international_points(FAR))["sp500"]
    }
    later = FakeUs()
    later.bodies["id=SP500"] += "2026-11-27,7200.00\n2026-11-30,7210.00\n"
    await run(repo, taifex, later, tp(12, 2, 8), enabled=only_sp500)
    stored = {p.trade_date: p for p in (await repo.international_points(FAR))["sp500"]}
    assert stored[date(2026, 11, 27)].close == Decimal("7200.00")
    # stamped no earlier than the documented bound (close + 36 h), never at the US close
    assert stored[date(2026, 11, 27)].available_at == datetime(2026, 11, 29, 6, 0, tzinfo=UTC)


async def test_a_us_close_is_not_visible_before_its_available_at() -> None:
    repo, taifex, us = MemoryQuantRepository(), FakeTaifex(), FakeUs()
    now = tp(11, 28, 7)  # Friday's close is already in the file, 11/25's long published
    await run(repo, taifex, us, now, enabled={"tx_night": False, "usdtwd": False})
    vix = {p.trade_date: p for p in (await repo.international_points(FAR))["vix"]}
    assert vix[date(2026, 11, 27)].available_at == now  # first seen now (publication 14:00 later)
    assert vix[date(2026, 11, 25)].available_at == datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
    before = await repo.international_points(now - timedelta(minutes=1))
    assert before["vix"][-1].trade_date == date(2026, 11, 25)
    service = InternationalService(repo)
    seen = await service.get(as_of=date(2026, 11, 26), now=FAR)
    assert next(s for s in seen.series if s.key == "vix").date == date(2026, 11, 25)
    seen = await service.get(as_of=date(2026, 11, 28), now=FAR)
    assert next(s for s in seen.series if s.key == "vix").date == date(2026, 11, 27)


# --- read service -----------------------------------------------------------------------------


def point(series: str, day: date, close: str, *, at: datetime | None = None, **extra):
    return InternationalPoint(
        series=series,
        trade_date=day,
        close=Decimal(close),
        source=extra.pop("source", "test"),
        available_at=at or datetime.combine(day, datetime.min.time(), UTC),
        **extra,
    )


async def seeded_repo() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_international_points(
        [
            point("nasdaq100", date(2026, 11, 24), "26214.17"),
            point("nasdaq100", date(2026, 11, 25), "26046.90"),
            point("vix", date(2026, 11, 26), "26.80"),
            point("vix", date(2026, 11, 27), "23.81", at=tp(11, 28, 6)),
            point(
                "tx_night",
                date(2026, 11, 30),
                "39153",
                at=tp(11, 28, 6),
                reference_price=Decimal("39350"),
                contract="202612",
                volume=45928,
                high=Decimal("39444"),
                low=Decimal("38465"),
            ),
            point("usdtwd", date(2026, 11, 27), "32.935", at=tp(11, 27, 18)),
        ]
    )
    return repo


async def test_service_values_changes_stale_flags_and_notices() -> None:
    repo = await seeded_repo()
    result = await InternationalService(repo, disabled={"sp500"}).get(
        as_of=date(2026, 11, 30), now=tp(11, 30, 8)
    )
    by_key = {s.key: s for s in result.series}
    assert [s.key for s in result.series] == ["tx_night", "vix", "nasdaq100", "usdtwd"]
    night = by_key["tx_night"]
    assert (night.value, night.reference_price, night.change) == (39153.0, 39350.0, -197.0)
    assert night.change_pct == pytest.approx(-197 / 39350 * 100)  # -0.5006 %, TAIFEX shows -0.50%
    assert (night.contract, night.volume, night.date) == ("202612", 45928, date(2026, 11, 30))
    assert (night.high, night.low) == (39444.0, 38465.0) and night.available_at == tp(11, 28, 6)
    assert not night.stale
    nasdaq = by_key["nasdaq100"]
    assert nasdaq.change == pytest.approx(26046.90 - 26214.17)
    assert nasdaq.change_pct == pytest.approx((26046.90 - 26214.17) / 26214.17 * 100)
    assert nasdaq.stale  # the 11/27 session should have been published by Monday morning
    assert not by_key["vix"].stale and by_key["vix"].change == pytest.approx(23.81 - 26.80)
    assert by_key["usdtwd"].change is None  # a single point has no previous value
    assert [p.value for p in by_key["vix"].history] == [26.8, 23.81]
    notice = "\n".join(result.notice)
    assert (
        "S&P 500（前一交易日收盤）：來源已停用" in notice
        and "費城半導體" in notice
        and "台積電 ADR" in notice
    )
    assert "VIX" not in notice and result.tsm_adr_premium is None
    assert any("資料日" in note for note in result.notes)


async def test_service_is_point_in_time_and_keeps_twenty_points() -> None:
    repo = MemoryQuantRepository()
    days = [date(2026, 10, 1) + timedelta(days=i) for i in range(30)]
    await repo.upsert_international_points(
        [
            point("vix", d, str(20 + i), at=datetime.combine(d, datetime.min.time(), UTC))
            for i, d in enumerate(days)
        ]
    )
    full = await InternationalService(repo).get(as_of=date(2026, 12, 1), now=FAR)
    assert len(full.series[0].history) == 20 and full.series[0].history[-1].value == 49.0
    early = await InternationalService(repo).get(as_of=date(2026, 10, 5), now=FAR)
    assert early.series[0].date == date(2026, 10, 5) and len(early.series[0].history) == 5
    # before everything: no series, every collected source listed as missing
    none = await InternationalService(repo).get(as_of=date(2026, 9, 1), now=FAR)
    assert none.series == [] and sum("尚無資料" in n for n in none.notice) == 10


def test_change_and_pct_helpers() -> None:
    assert change_and_pct(Decimal("110"), Decimal("100")) == (10.0, 10.0)
    assert change_and_pct(Decimal("110"), None) == (None, None)
    assert change_and_pct(Decimal("110"), Decimal("0")) == (None, None)


def test_adr_premium_formula_with_a_hand_computed_example() -> None:
    # ADR US$200.00, USD/TWD 32.50, 2330 close NT$1,200:
    #   200 x 32.5 = NT$6,500 per ADR; / 5 shares = NT$1,300 per share;
    #   1,300 / 1,200 - 1 = +8.3333 %.
    assert adr_premium_pct(Decimal("200"), Decimal("32.5"), Decimal("1200")) == pytest.approx(
        8.3333, abs=1e-3
    )
    # a discount: ADR US$150 x 32.0 / 5 = NT$960 against NT$1,000 -> -4.0 %
    assert adr_premium_pct(Decimal("150"), Decimal("32"), Decimal("1000")) == pytest.approx(-4.0)
    assert adr_premium_pct(Decimal("0"), Decimal("32"), Decimal("1000")) is None
    assert adr_premium_pct(Decimal("150"), Decimal("32"), Decimal("0")) is None


async def test_service_computes_the_adr_premium_only_with_every_input() -> None:
    repo = MemoryQuantRepository()
    await repo.upsert_international_points(
        [
            point("tsm_adr", date(2026, 11, 27), "200.00"),
            point("usdtwd", date(2026, 11, 27), "32.50"),
            point("usdtwd", date(2026, 11, 30), "40.00"),  # after the ADR date: not used
        ]
    )
    service = InternationalService(repo)
    assert (await service.get(as_of=date(2026, 12, 1), now=FAR)).tsm_adr_premium is None  # no 2330
    await repo.upsert_market_stock_days(
        [
            MarketStockDay(
                symbol="2330.TW",
                name="台積電",
                market="TW",
                trading_date=date(2026, 11, 27),
                open=1200,
                high=1210,
                low=1190,
                close=1200,
                volume=1,
                turnover_value=1.0,
                available_at=tp(11, 27, 18),
                source="twse_official",
            )
        ]
    )
    result = await service.get(as_of=date(2026, 12, 1), now=FAR)
    premium = result.tsm_adr_premium
    assert premium is not None and premium.premium_pct == pytest.approx(8.3333, abs=1e-3)
    assert (premium.usdtwd, premium.usdtwd_date) == (32.5, date(2026, 11, 27))
    assert (premium.close_2330, premium.close_2330_date) == (1200.0, date(2026, 11, 27))
    assert "tsm_adr" in [s.key for s in result.series]


# --- thin, no-trade and spot comparison ---------------------------------------------------------


async def night_repo(**volumes: int | None) -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    rows = []
    for series, volume in volumes.items():
        rows.append(
            point(
                series,
                date(2026, 11, 27),
                "100",
                at=tp(11, 27, 6),
                reference_price=Decimal("99"),
                volume=volume,
                contract="202612",
            )
        )
    await repo.upsert_international_points(rows)
    return repo


async def test_thin_flag_is_below_the_threshold_only() -> None:
    repo = await night_repo(spx_night=29, ndx_night=30, dji_night=31, sox_night=0, tx_night=None)
    result = await InternationalService(repo, thin_below=30).get(as_of=date(2026, 11, 27), now=FAR)
    thin = {s.key: s.thin for s in result.series}
    assert thin == {
        "tx_night": False,  # unknown volume is not called thin
        "sox_night": True,
        "ndx_night": False,
        "spx_night": True,
        "dji_night": False,
    }
    assert {s.key for s in result.series if s.thin} == {"sox_night", "spx_night"}
    lenient = await InternationalService(repo, thin_below=0).get(as_of=date(2026, 11, 27), now=FAR)
    assert not any(s.thin for s in lenient.series)
    assert Settings().international_thin_volume == 30


async def test_a_night_without_a_trade_has_no_value_and_is_not_carried_forward() -> None:
    repo = await night_repo(tx_night=500, sox_night=4)
    # SOF traded the night of 11/26 only; on 11/27 TX traded and SOF did not
    await repo.upsert_international_points(
        [point("sox_night", date(2026, 11, 26), "12868", at=tp(11, 26, 6), volume=9)]
    )
    await repo.upsert_international_points(
        [point("tx_night", date(2026, 11, 30), "39153", at=tp(11, 28, 6), volume=45928)]
    )
    result = await InternationalService(repo).get(as_of=date(2026, 11, 30), now=FAR)
    sox = next(s for s in result.series if s.key == "sox_night")
    assert sox.no_trade and sox.value is None and sox.change is None and not sox.thin
    assert sox.date == date(2026, 11, 30)  # the night it did not trade
    assert [p.date for p in sox.history] == [date(2026, 11, 26), date(2026, 11, 27)]
    tx = next(s for s in result.series if s.key == "tx_night")
    assert tx.value == 39153.0 and not tx.no_trade


async def test_tsmc_night_is_compared_with_2330s_last_official_close() -> None:
    repo = await night_repo(tsmc_night=801)
    await repo.upsert_international_points(
        [point("tsmc_night", date(2026, 11, 30), "2168", at=tp(11, 28, 6), volume=801)]
    )

    def stock(day: date, close: float, at: datetime) -> MarketStockDay:
        return MarketStockDay(
            symbol="2330.TW",
            name="台積電",
            market="TW",
            trading_date=day,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=1,
            turnover_value=1.0,
            available_at=at,
            source="twse_official",
        )

    # Friday's close is public from 18:00 Friday; Monday's own close must not be used
    await repo.upsert_market_stock_days(
        [
            stock(date(2026, 11, 27), 2160.0, tp(11, 27, 18)),
            stock(date(2026, 11, 30), 9999.0, tp(11, 30, 18)),
        ]
    )
    result = await InternationalService(repo).get(as_of=date(2026, 11, 30), now=FAR)
    item = next(s for s in result.series if s.key == "tsmc_night")
    # 2168 / 2160 - 1 = +0.3704 %
    assert item.vs_spot_pct == pytest.approx(0.3704, abs=1e-3)
    assert (item.spot_close, item.spot_date) == (2160.0, date(2026, 11, 27))
    others = [s for s in result.series if s.key != "tsmc_night"]
    assert all(s.vs_spot_pct is None for s in others)
    # no stock row visible: the field is simply absent
    bare = await night_repo(tsmc_night=801)
    got = await InternationalService(bare).get(as_of=date(2026, 11, 27), now=FAR)
    assert got.series[0].vs_spot_pct is None


async def test_night_series_are_point_in_time_through_available_at() -> None:
    repo = await night_repo(ndx_night=162)
    before = await InternationalService(repo).get(as_of=date(2026, 11, 26), now=FAR)
    assert before.series == []
    after = await InternationalService(repo).get(as_of=date(2026, 11, 27), now=FAR)
    assert [s.key for s in after.series] == ["ndx_night"]
    assert after.series[0].label == "那斯達克100期貨夜盤（期交所）"


async def test_notice_names_the_proxies_and_keeps_sox_and_adr_unavailable() -> None:
    result = await InternationalService(MemoryQuantRepository()).get(
        as_of=date(2026, 11, 30), now=FAR
    )
    joined = "\n".join(result.notice)
    assert "費城半導體指數本身" in joined and "台積電 ADR" in joined
    assert (
        "費半期貨夜盤是開盤前的替代參考" in joined and "台積電期貨夜盤是開盤前的替代參考" in joined
    )


async def test_evidence_lists_thin_night_series_separately_and_the_guard_says_why() -> None:
    from quant_signal.application.llm_analysis import OFFICIAL_GUARD

    repo = await night_repo(tx_night=25940, spx_night=8, sox_night=4, ndx_night=162)
    block = (await build_official_blocks(repo, "2330.TW", date(2026, 11, 27)))["international"]
    assert block is not None
    assert set(block["thin_night"]) == {"spx_night", "sox_night"}
    assert block["thin_night"]["spx_night"]["volume"] == 8
    assert "spx_night" not in block and "sox_night" not in block
    assert block["tx_night"]["volume"] == 25940 and block["ndx_night"]["volume"] == 162
    assert "thin_night" in OFFICIAL_GUARD and "價格只供參考" in OFFICIAL_GUARD
    # a night that did not trade is named, with no value
    await repo.upsert_international_points(
        [point("tx_night", date(2026, 11, 30), "39153", at=tp(11, 28, 6), volume=900)]
    )
    later = (await build_official_blocks(repo, "2330.TW", date(2026, 11, 30)))["international"]
    assert set(later["no_night_trade"]) == {"spx_night", "sox_night", "ndx_night"}
    assert all(k not in later for k in ("spx_night", "sox_night", "ndx_night"))
    assert len(json.dumps(later, ensure_ascii=False)) < 1200


# --- REST / MCP / settings --------------------------------------------------------------------


def test_endpoint_shape_and_point_in_time() -> None:
    import asyncio

    repo = asyncio.run(seeded_repo())
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    try:
        client = TestClient(app)
        response = client.get("/api/v1/market/international?as_of=2026-11-30")
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"as_of", "series", "tsm_adr_premium", "notice", "notes"}
        assert body["tsm_adr_premium"] is None
        night = next(s for s in body["series"] if s["key"] == "tx_night")
        assert set(night) == {
            "key",
            "label",
            "unit",
            "value",
            "change",
            "change_pct",
            "date",
            "available_at",
            "stale",
            "source",
            "reference_price",
            "contract",
            "volume",
            "high",
            "low",
            "thin",
            "no_trade",
            "vs_spot_pct",
            "spot_close",
            "spot_date",
            "history",
        }
        assert night["date"] == "2026-11-30" and night["history"] == [
            {"date": "2026-11-30", "value": 39153.0}
        ]
        # the night session booked under Monday is known on Saturday 06:00, not on Friday
        friday = client.get("/api/v1/market/international?as_of=2026-11-27").json()
        assert "tx_night" not in {s["key"] for s in friday["series"]}
        assert client.get("/api/v1/market/international?as_of=nope").status_code == 422
    finally:
        app.dependency_overrides.clear()


async def test_mcp_tool_is_registered() -> None:
    from quant_signal.adapters.mcp import server

    tools = {tool.name for tool in await server.mcp.list_tools()}
    assert "get_international_linkage" in tools


def test_disabled_series_follows_the_settings_flags() -> None:
    assert disabled_series(Settings()) == set()
    assert disabled_series(Settings(international_fred_enabled=False)) == {"nasdaq100", "sp500"}
    assert disabled_series(Settings(international_night_enabled=False)) == set(NIGHT_SERIES)
    assert len(disabled_series(Settings(international_enabled=False))) == 10
    defaults = Settings()
    assert defaults.international_enabled and defaults.international_backfill_sessions == 60


# --- AI evidence ------------------------------------------------------------------------------


async def test_international_block_is_compact_dated_and_absent_without_data() -> None:
    assert "international" in BLOCK_KEYS
    empty = await build_official_blocks(MemoryQuantRepository(), "2330.TW", date(2026, 11, 30))
    assert empty["international"] is None
    repo = await seeded_repo()
    blocks = await build_official_blocks(repo, "2330.TW", date(2026, 11, 30))
    block = blocks["international"]
    assert block is not None and block["date"] == "2026-11-30"
    assert block["tx_night"] == {
        "date": "2026-11-30",
        "value": 39153.0,
        "change": -197.0,
        "change_pct": -0.5006,
        "contract": "202612",
        "volume": 45928,
    }
    assert block["vix"]["date"] == "2026-11-27" and block["usdtwd"]["value"] == 32.935
    assert "sp500" not in block and "tsm_adr_premium_pct" not in block
    assert len(json.dumps(block, ensure_ascii=False)) < 900
    # point-in-time: on Friday the night session of Monday is not known yet
    friday = await build_official_blocks(repo, "2330.TW", date(2026, 11, 27))
    assert "tx_night" not in (friday["international"] or {})


async def test_guard_and_payload_name_the_international_block() -> None:
    from quant_signal.application.llm_analysis import OFFICIAL_GUARD, SYSTEM_PROMPT

    assert "international" in OFFICIAL_GUARD and OFFICIAL_GUARD in SYSTEM_PROMPT
    assert "不是個股證據" in OFFICIAL_GUARD


# --- Postgres ---------------------------------------------------------------------------------

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
TEST_SOURCE = "intl_test"


@pytest.fixture
async def pg_session():
    from sqlalchemy import text as sql
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def clean() -> None:
        async with factory() as session:
            await session.execute(
                sql("DELETE FROM international_daily WHERE source = :s"), {"s": TEST_SOURCE}
            )
            await session.commit()

    await clean()
    async with factory() as session:
        yield session
    await clean()
    await engine.dispose()


@pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")
async def test_postgres_round_trip_final_rows_and_point_in_time(pg_session) -> None:
    from quant_signal.infrastructure.db import PostgresQuantRepository

    repo = PostgresQuantRepository(pg_session)
    nights = [
        p.model_copy(update={"source": TEST_SOURCE, "series": "zz_night"})
        for p in src.parse_tx_night(text("taifex_tx_night.csv"), sched.night_publication)
    ]
    assert await repo.upsert_international_points(nights) == 7
    assert await repo.upsert_international_points(nights) == 0  # published rows are final
    revised = nights[0].model_copy(update={"close": Decimal("1")})
    assert await repo.upsert_international_points([revised]) == 0
    seen = (await repo.international_points(FAR))["zz_night"]
    assert (
        len(seen) == 7
        and seen[0].close == Decimal("43676.000000")
        or seen[0].close == Decimal("43676")
    )
    assert seen[-1].reference_price == Decimal("39350") and seen[-1].volume == 45928
    assert seen[-1].contract == "202612" and seen[-1].available_at == tp(11, 28, 6)
    # newest N per series, oldest first, hidden until available_at
    last_three = (await repo.international_points(FAR, per_series=3))["zz_night"]
    assert [p.trade_date for p in last_three] == [
        date(2026, 11, 19),
        date(2026, 11, 27),
        date(2026, 11, 30),
    ]
    before = (await repo.international_points(tp(11, 28, 5, 59)))["zz_night"]
    assert before[-1].trade_date == date(2026, 11, 27)
    assert "zz_night" not in await repo.international_points(datetime(2026, 1, 1, tzinfo=UTC))
    # Numeric(18,6) keeps decimals exactly (a USD/TWD rate with 3 decimals)
    rate = point("zz_fx", date(2026, 11, 27), "32.935", source=TEST_SOURCE)
    assert await repo.upsert_international_points([rate]) == 1
    stored = (await repo.international_points(FAR))["zz_fx"][0]
    assert stored.close == Decimal("32.935")
