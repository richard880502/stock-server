from __future__ import annotations

import asyncio
import importlib.util
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.adapters.rest.security import Principal, require_principal
from quant_signal.application import holders_data as sched
from quant_signal.application.official_queries import StockHoldersService
from quant_signal.application.stocks import StockNotFound
from quant_signal.domain.models import (
    ForeignHolding,
    MarketIndustry,
    MarketStockDay,
    ShareholdingDistribution,
)
from quant_signal.infrastructure.db.models import Base
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers import holders as src

FIXTURES = Path(__file__).parent / "fixtures" / "holders"
FETCHED = datetime(2026, 11, 28, 2, 0, tzinfo=UTC)
FAR = datetime(2027, 1, 1, tzinfo=UTC)
MARKETS = {
    "2317": "2317.TW",
    "2330": "2330.TW",
    "2454": "2454.TW",
    "1101": "1101.TW",
    "5388": "5388.TWO",
    "6488": "6488.TWO",
}


def tdcc_text() -> str:
    return (FIXTURES / "tdcc_sample.csv").read_text(encoding="utf-8")


def twse_payload() -> dict:
    return json.loads((FIXTURES / "twse_qfiis.json").read_text())


def tpex_payload() -> dict:
    return json.loads((FIXTURES / "tpex_qfii.json").read_text())


# --- TDCC parser -----------------------------------------------------------------------


def test_tdcc_parses_tiers_thresholds_and_symbols() -> None:
    rows = src.parse_tdcc_distribution(tdcc_text(), markets=MARKETS, available_at=FETCHED)
    by_symbol = {row.symbol: row for row in rows}
    # ETFs (0050, 00400A) and the bond-like 000218 are not in the symbol map.
    assert set(by_symbol) == {"1101.TW", "2317.TW", "2330.TW", "2454.TW", "5388.TWO", "6488.TWO"}

    hon_hai = by_symbol["2317.TW"]
    assert hon_hai.data_date == date(2026, 11, 20)
    assert hon_hai.total_holders == 1_139_408
    assert hon_hai.total_shares == 14_075_746_497
    # levels 12-15: > 400,000 shares
    assert hon_hai.holders_ge400 == 329 + 165 + 130 + 831
    assert hon_hai.pct_ge400 == pytest.approx(69.39, abs=0.01)
    assert hon_hai.holders_ge1000 == 831
    assert hon_hai.pct_ge1000 == pytest.approx(66.60, abs=0.01)
    # levels 1-3: 10 lots or fewer
    assert hon_hai.retail_holders == 433_565 + 544_014 + 83_452
    assert hon_hai.retail_pct == pytest.approx(0.70 + 8.00 + 4.43, abs=0.05)
    # raw tiers 1-16 kept, 17 (合計) only as the totals
    assert [t.level for t in hon_hai.tiers] == list(range(1, 17))
    assert hon_hai.tiers[15].shares == 14_000  # 差異數調整
    assert hon_hai.source == "tdcc_opendata" and hon_hai.available_at == FETCHED


def test_tdcc_handles_bom_crlf_blank_lines_and_odd_rows() -> None:
    text = tdcc_text()
    assert text.startswith("﻿") or "資料日期" in text
    messy = "﻿" + text.lstrip("﻿").replace("\r\n", "\r\n\r\n", 3)
    messy += "\r\n20261120,2330  ,x,1,2,3\r\n"  # garbage level -> drops 2330 entirely
    messy += "20261120,9999  ,17,5,5000,100.00\r\n"  # unknown code
    messy += "garbage\r\n"
    rows = {
        r.symbol for r in src.parse_tdcc_distribution(messy, markets=MARKETS, available_at=FETCHED)
    }
    assert "2330.TW" not in rows and "2317.TW" in rows and "9999.TW" not in rows


def test_tdcc_drops_security_without_total_row_and_accepts_roc_or_slash_dates() -> None:
    partial = "資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%\r\n"
    partial += "20261120,1101  ,15,3,3000000,100.00\r\n"  # no level 17
    partial += '1151120,2330  ,15,"1,000","3,000,000",100.00\r\n'  # ROC date, commas
    partial += '1151120,2330  ,17,"1,000","3,000,000",100.00\r\n'
    rows = src.parse_tdcc_distribution(partial, markets=MARKETS, available_at=FETCHED)
    assert [r.symbol for r in rows] == ["2330.TW"]
    assert rows[0].data_date == date(2026, 11, 20)
    assert rows[0].total_shares == 3_000_000 and rows[0].pct_ge1000 == 100.0
    assert rows[0].retail_holders == 0


# --- foreign holding parsers -------------------------------------------------------------


def test_twse_qfiis_parser() -> None:
    rows = {r.symbol: r for r in src.parse_twse_qfiis(twse_payload(), available_at=FETCHED)}
    # ETFs (0050, 00400A, 00419A) are dropped; common stocks kept
    assert set(rows) == {"1101.TW", "2317.TW", "2330.TW", "2454.TW"}
    tsmc = rows["2330.TW"]
    assert tsmc.trading_date == date(2026, 11, 26)
    assert tsmc.shares_outstanding == 25_932_370_067  # "25,932,370,067"
    assert tsmc.foreign_shares == 17_526_865_407
    assert tsmc.foreign_holding_pct == pytest.approx(67.58)
    assert tsmc.source == "twse_qfiis"


def test_twse_qfiis_non_ok_and_bad_payloads_yield_nothing() -> None:
    assert src.parse_twse_qfiis({"stat": "查詢日期大於可查詢最大日期"}, available_at=FETCHED) == []
    assert src.parse_twse_qfiis([], available_at=FETCHED) == []
    broken = twse_payload()
    broken["fields"] = ["a", "b"]
    with pytest.raises(ValueError):
        src.parse_twse_qfiis(broken, available_at=FETCHED)


def test_tpex_qfii_parser_uses_roc_date_and_percent_strings() -> None:
    rows = {r.symbol: r for r in src.parse_tpex_qfii(tpex_payload(), available_at=FETCHED)}
    assert set(rows) == {"8455.TWO", "5276.TWO", "6629.TWO", "2035.TWO", "6856.TWO", "6488.TWO"}
    row = rows["6488.TWO"]
    assert row.trading_date == date(2026, 11, 26)
    assert row.shares_outstanding == 528_113_725
    assert row.foreign_shares == 162_697_999
    assert row.foreign_holding_pct == pytest.approx(30.8)
    assert rows["6856.TWO"].foreign_shares == 1000
    empty = {"tables": [{"date": "115/11/28", "totalCount": 0, "data": []}], "stat": "ok"}
    assert src.parse_tpex_qfii(empty, available_at=FETCHED) == []


def test_request_params() -> None:
    assert src.twse_qfiis_params(date(2026, 11, 26)) == {
        "date": "20261126",
        "selectType": "ALLBUT0999",
        "response": "json",
    }
    assert src.tpex_qfii_params(date(2026, 1, 5))["d"] == "115/01/05"


# --- storage and reads -----------------------------------------------------------------


def week(symbol: str, data_date: date, pct400: float, *, at: datetime) -> ShareholdingDistribution:
    return ShareholdingDistribution(
        symbol=symbol,
        data_date=data_date,
        total_holders=1000,
        total_shares=10_000_000,
        holders_ge400=10,
        pct_ge400=pct400,
        holders_ge1000=5,
        pct_ge1000=pct400 / 2,
        retail_holders=800,
        retail_pct=10.0,
        source="tdcc_opendata",
        available_at=at,
    )


async def test_upsert_is_idempotent_and_reads_are_point_in_time() -> None:
    repo = MemoryQuantRepository()
    at = datetime(2026, 11, 28, 2, tzinfo=UTC)
    rows = [week("2330.TW", date(2026, 11, 20), 70.0, at=at)]
    assert await repo.upsert_shareholding_distribution(rows) == 1
    assert await repo.upsert_shareholding_distribution(rows) == 0
    before = at - timedelta(days=1)
    assert await repo.latest_shareholding_pairs(before) == {}
    assert (await repo.shareholding_history("2330.TW", before)) == []


async def test_pairs_prefer_four_weeks_back_else_previous_week() -> None:
    repo = MemoryQuantRepository()
    at = datetime(2026, 12, 20, tzinfo=UTC)
    fridays = [date(2026, 11, 20) - timedelta(weeks=n) for n in range(6)]  # newest first
    await repo.upsert_shareholding_distribution(
        [week("2330.TW", d, 70.0 - i, at=at) for i, d in enumerate(fridays)]
        + [week("2317.TW", d, 50.0, at=at) for d in fridays[:2]]  # only 2 weeks of history
        + [week("2454.TW", fridays[0], 40.0, at=at)]  # a single week
    )
    pairs = await repo.latest_shareholding_pairs(at)
    tsmc = pairs["2330.TW"]
    assert tsmc.latest.data_date == date(2026, 11, 20)
    assert tsmc.prior is not None and tsmc.prior.data_date == date(2026, 10, 23)  # 4 weeks back
    assert pairs["2317.TW"].prior.data_date == date(2026, 11, 13)  # previous available
    assert pairs["2454.TW"].prior is None
    assert not hasattr(tsmc.latest, "tiers")  # lean


async def test_latest_foreign_holdings_take_newest_day_per_symbol() -> None:
    repo = MemoryQuantRepository()

    def held(symbol: str, day: date, pct: float, at: datetime) -> ForeignHolding:
        return ForeignHolding(
            symbol=symbol,
            trading_date=day,
            shares_outstanding=1000,
            foreign_shares=int(pct * 10),
            foreign_holding_pct=pct,
            source="twse_qfiis",
            available_at=at,
        )

    early, late = datetime(2026, 11, 25, 12, tzinfo=UTC), datetime(2026, 11, 26, 12, tzinfo=UTC)
    rows = [
        held("2330.TW", date(2026, 11, 24), 60.0, early),
        held("2330.TW", date(2026, 11, 25), 61.0, late),
        held("2317.TW", date(2026, 11, 24), 39.0, early),
    ]
    assert await repo.upsert_foreign_holding(rows) == 3
    assert await repo.upsert_foreign_holding(rows) == 0
    now = await repo.latest_foreign_holdings(late)
    assert now["2330.TW"].foreign_holding_pct == 61.0 and now["2317.TW"].foreign_holding_pct == 39.0
    then = await repo.latest_foreign_holdings(early)
    assert then["2330.TW"].foreign_holding_pct == 60.0  # the 25th was not yet fetched
    assert (await repo.latest_foreign_holding("2330.TW", late)).trading_date == date(2026, 11, 25)
    assert await repo.latest_foreign_holding("9999.TW", late) is None


# --- scheduler -------------------------------------------------------------------------


class FakeExchanges:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.requests: Counter[str] = Counter()
        self.fail = fail or set()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        key = f"{url.host}{url.path}"
        self.requests[key] += 1
        if key in self.fail:
            return httpx.Response(500)
        if url.host == "opendata.tdcc.com.tw":
            return httpx.Response(200, content=b"\xef\xbb\xbf" + tdcc_text().encode())
        if url.host == "www.twse.com.tw":
            return httpx.Response(200, json=twse_payload())
        return httpx.Response(200, json=tpex_payload())


TDCC_KEY = "opendata.tdcc.com.tw/getOD.ashx"
TWSE_KEY = "www.twse.com.tw/rwd/zh/fund/MI_QFIIS"
TPEX_KEY = "www.tpex.org.tw/web/stock/3insti/qfii/qfii_result.php"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(sched, "MIN_TDCC_ROWS", 1)
    monkeypatch.setattr(sched, "MIN_FOREIGN_ROWS", 1)


def taipei(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC) - timedelta(hours=8)


async def seeded_repo() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_industries(
        [
            MarketIndustry(
                symbol=symbol,
                market="TWO" if symbol.endswith(".TWO") else "TW",
                industry_code="24",
                industry_name="半導體業",
                source="twse_openapi",
                available_at=FETCHED,
            )
            for symbol in MARKETS.values()
        ]
    )
    return repo


def test_slots_and_window() -> None:
    assert sched.tdcc_slot(taipei(28, 7, 59)) is None  # Saturday early morning
    assert sched.tdcc_slot(taipei(28, 8)) == "2026-11-28-am"
    assert sched.tdcc_slot(taipei(28, 17)) == "2026-11-28-pm"
    # Friday 16:00: today is not published yet; 17:00 it counts
    assert sched.foreign_days(taipei(27, 16), 3) == [
        date(2026, 11, 24),
        date(2026, 11, 25),
        date(2026, 11, 26),
    ]
    assert sched.foreign_days(taipei(27, 17), 2) == [date(2026, 11, 26), date(2026, 11, 27)]
    # weekend: last two weekdays
    assert sched.foreign_days(taipei(29, 12), 2) == [date(2026, 11, 26), date(2026, 11, 27)]


async def test_refresh_stores_both_datasets_and_is_idempotent() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges()
    now = taipei(27, 18)
    written = await sched.refresh_holders_data(
        repo, exchange, exchange, now=now, attempts={}, request_interval=0
    )
    assert written["tdcc_shareholding"] == 6
    assert written["foreign_holding"] > 0
    assert len(await repo.latest_shareholding_pairs(FAR)) == 6
    # 11-23..25 are empty (recorded), 26 stored, today (27) not published -> retry later
    days = [f"2026-11-{d}" for d in (23, 24, 25, 26, 27)]
    for dataset in ("foreign_holding_twse", "foreign_holding_tpex"):
        coverage = await repo.list_fetch_coverage(sched.SOURCE, dataset, "*", days)
        assert set(coverage) == {"2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"}
        assert coverage["2026-11-25"].status == "empty" and coverage["2026-11-26"].status == "ok"

    exchange.requests.clear()
    again = await sched.refresh_holders_data(
        repo, exchange, exchange, now=now, attempts={}, request_interval=0
    )
    assert TDCC_KEY not in exchange.requests  # same slot already recorded
    assert again.get("tdcc_shareholding") is None
    # only the still-missing day is asked for again
    assert exchange.requests[TWSE_KEY] == 1 and exchange.requests[TPEX_KEY] == 1


async def test_next_slot_refetches_tdcc_but_adds_nothing() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges()
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(28, 9), attempts={}, request_interval=0
    )
    written = await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(28, 18), attempts={}, request_interval=0
    )
    assert written["tdcc_shareholding"] == 0  # same data_date: nothing new
    assert len(await repo.latest_shareholding_pairs(FAR)) == 6


async def test_failure_is_retried_later_and_never_raises() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges(fail={TDCC_KEY, TWSE_KEY})
    attempts: dict[str, datetime] = {}
    now = taipei(27, 18)
    written = await sched.refresh_holders_data(
        repo, exchange, exchange, now=now, attempts=attempts, fetch_attempts=2, request_interval=0
    )
    assert "tdcc_shareholding" not in written
    assert set(attempts) == {"tdcc_shareholding", "foreign_holding"}
    assert not await repo.latest_shareholding_pairs(FAR)
    # TPEx side of the first day was still stored, but nothing was marked done
    assert (
        await repo.list_fetch_coverage(sched.SOURCE, sched.FOREIGN_HOLDING, "*", ["2026-11-23"])
        == {}
    )

    exchange.requests.clear()
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=now + timedelta(minutes=5),
        attempts=attempts,
        request_interval=0,
    )
    assert not exchange.requests  # inside the retry window

    exchange.fail.clear()
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=now + timedelta(minutes=11),
        attempts=attempts,
        request_interval=0,
    )
    assert (
        len(await repo.latest_shareholding_pairs(FAR)) == 6 and "tdcc_shareholding" not in attempts
    )


async def test_tdcc_needs_industry_classification_first() -> None:
    repo, exchange = MemoryQuantRepository(), FakeExchanges()
    attempts: dict[str, datetime] = {}
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=taipei(28, 9),
        attempts=attempts,
        foreign_enabled=False,
        request_interval=0,
    )
    assert "tdcc_shareholding" in attempts and not await repo.latest_shareholding_pairs(FAR)
    assert TDCC_KEY not in exchange.requests


async def test_flags_disable_datasets() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges()
    written = await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(27, 18), tdcc_enabled=False, foreign_enabled=False
    )
    assert written == {} and not exchange.requests


# --- API -------------------------------------------------------------------------------


@pytest.fixture
async def api_repo() -> MemoryQuantRepository:
    repo = await seeded_repo()
    exchange = FakeExchanges()
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(27, 18), attempts={}, request_interval=0
    )
    return repo


async def test_holders_service_series_and_foreign(api_repo) -> None:
    result = await StockHoldersService(api_repo).get("2330.TW", as_of=date(2026, 11, 28))
    assert result.symbol == "2330.TW"
    assert [p.data_date for p in result.series] == [date(2026, 11, 20)]
    assert result.shares_outstanding == 25_932_370_067
    assert result.foreign_holding_pct == pytest.approx(67.58)
    assert result.foreign_data_date == date(2026, 11, 26)
    early = await StockHoldersService(api_repo).get("2330.TW", as_of=date(2026, 11, 20))
    assert early.series == [] and early.shares_outstanding is None  # fetched on the 27th
    with pytest.raises(StockNotFound):
        await StockHoldersService(api_repo).get("9998", as_of=date(2026, 11, 28))


def test_holders_endpoint(api_repo) -> None:
    app.dependency_overrides[get_repository] = lambda: api_repo
    app.dependency_overrides[require_principal] = lambda: Principal("anonymous")
    try:
        client = TestClient(app)
        response = client.get("/api/v1/stocks/2330.TW/holders?as_of=2026-11-28")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["series"][0]["pct_ge1000"] > 0 and body["foreign_holding_pct"] == 67.58
        assert client.get("/api/v1/stocks/9998/holders").status_code == 404
    finally:
        app.dependency_overrides.clear()


# --- migration and Postgres statements ----------------------------------------------------

MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / "0017_holders_data.py"
TABLES = ("shareholding_distribution_weekly", "foreign_holding_daily")


class _Recorder:
    def __init__(self) -> None:
        self.tables: dict[str, tuple] = {}
        self.indexes: dict[str, tuple] = {}
        self.dropped: list[str] = []

    def create_table(self, name, *items):
        self.tables[name] = items

    def create_index(self, name, table, columns):
        self.indexes[name] = (table, tuple(columns))

    def drop_index(self, name, table_name):
        self.indexes.pop(name, None)

    def drop_table(self, name):
        self.dropped.append(name)


@pytest.fixture
def migration():
    spec = importlib.util.spec_from_file_location("migration_0017", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    recorder = _Recorder()
    module.op = recorder
    return module, recorder


def test_migration_matches_orm(migration) -> None:
    module, recorder = migration
    assert module.revision == "0017_holders_data"
    module.upgrade()
    assert set(recorder.tables) == set(TABLES)
    for name in TABLES:
        orm = Base.metadata.tables[name]
        items = recorder.tables[name]
        columns = {i.name: i for i in items if isinstance(i, sa.Column)}
        assert set(columns) == {c.name for c in orm.columns}, name
        for column in orm.columns:
            assert type(columns[column.name].type) is type(column.type), (name, column.name)
        pk = next(i for i in items if isinstance(i, sa.PrimaryKeyConstraint))
        assert list(pk._pending_colargs) == [c.name for c in orm.primary_key.columns], name
    orm_indexes = {
        index.name: (table.name, tuple(c.name for c in index.columns))
        for table in (Base.metadata.tables[n] for n in TABLES)
        for index in table.indexes
    }
    assert recorder.indexes == orm_indexes
    module.downgrade()
    assert set(recorder.dropped) == set(TABLES) and recorder.indexes == {}


class _Result:
    rowcount = 0

    def scalar(self):
        return date(2026, 11, 20)

    def scalars(self):
        return self

    def mappings(self):
        return iter(())

    def first(self):
        return None

    def all(self):
        return []

    def __iter__(self):
        return iter(())


class _StubSession:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def execute(self, statement):
        from sqlalchemy.dialects import postgresql

        self.sql.append(str(statement.compile(dialect=postgresql.dialect())))
        return _Result()

    async def commit(self) -> None:
        pass


async def test_postgres_statements_compile_with_point_in_time_filters() -> None:
    from quant_signal.infrastructure.db.repository import PostgresQuantRepository

    session = _StubSession()
    repo = PostgresQuantRepository(session)  # type: ignore[arg-type]
    cutoff = FETCHED
    await repo.latest_shareholding_pairs(cutoff)
    await repo.latest_foreign_holdings(cutoff)
    await repo.latest_foreign_holding("2330.TW", cutoff)
    await repo.shareholding_history("2330.TW", cutoff)
    await repo.upsert_shareholding_distribution(
        [week("2330.TW", date(2026, 11, 20), 70.0, at=cutoff)]
    )
    assert all("available_at <=" in sql for sql in session.sql[:5])
    assert any("CROSS JOIN LATERAL" in sql for sql in session.sql)  # a probe per symbol
    assert any("ON CONFLICT DO NOTHING" in sql for sql in session.sql)


# --- data-integrity fixes ------------------------------------------------------------------


class StaggeredExchanges(FakeExchanges):
    """TWSE answers with its rows; TPEx has not published the day's table until released."""

    def __init__(self) -> None:
        super().__init__()
        self.tpex_ready = False
        self.twse_dates: list[str] = []

    def _handle(self, request):
        if request.url.host == "www.twse.com.tw":
            self.twse_dates.append(request.url.params["date"])
        if request.url.host == "www.tpex.org.tw" and not self.tpex_ready:
            self.requests[f"{request.url.host}{request.url.path}"] += 1
            return httpx.Response(200, json={"tables": [], "stat": "ok", "date": "20261126"})
        return super()._handle(request)


async def test_foreign_day_is_not_done_after_only_one_exchange_answered() -> None:
    repo, exchange, attempts = await seeded_repo(), StaggeredExchanges(), {}
    now = taipei(27, 18)
    common = dict(attempts=attempts, request_interval=0, tdcc_enabled=False, foreign_window=2)
    await sched.refresh_holders_data(repo, exchange, exchange, now=now, **common)
    day = "2026-11-26"
    assert await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_twse", "*", [day])
    assert not await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_tpex", "*", [day])
    assert repo.foreign_rows and not any(key[0].endswith(".TWO") for key in repo.foreign_rows)
    exchange.tpex_ready = True
    exchange.requests.clear()
    exchange.twse_dates.clear()
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=now + timedelta(days=1), **common
    )
    assert "20261126" not in exchange.twse_dates  # TWSE is recorded for 11-26: not asked again
    assert exchange.requests[TPEX_KEY] >= 1
    assert await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_tpex", "*", [day])
    assert any(key[0].endswith(".TWO") for key in repo.foreign_rows)  # the OTC rows arrived


async def test_first_deploy_fetches_tdcc_on_the_next_tick_outside_the_slots() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges()
    early = taipei(28, 3)  # 03:00: neither the 08:00 nor the 17:00 slot
    assert sched.tdcc_slot(early) is None
    assert not await repo.has_shareholding_distribution()
    written = await sched.refresh_holders_data(
        repo, exchange, exchange, now=early, attempts={}, request_interval=0, foreign_enabled=False
    )
    assert written["tdcc_shareholding"] == 6 and exchange.requests[TDCC_KEY] == 1
    assert await repo.has_shareholding_distribution()
    exchange.requests.clear()
    await sched.refresh_holders_data(  # data present: back to the slots
        repo,
        exchange,
        exchange,
        now=early + timedelta(minutes=5),
        attempts={},
        request_interval=0,
        foreign_enabled=False,
    )
    assert TDCC_KEY not in exchange.requests


def test_past_foreign_rows_are_stamped_with_their_publication_time() -> None:
    fetched = taipei(28, 9)  # Saturday morning, long after Thursday's 21:00
    thursday = date(2026, 11, 26)
    published = datetime(2026, 11, 26, 21, 0, tzinfo=sched.TAIPEI)
    assert sched.foreign_available_at(thursday, fetched) == published
    # never later than the fetch itself (the same evening, before 21:00 has passed)
    early_fetch = datetime(2026, 11, 27, 5, 0, tzinfo=sched.TAIPEI)  # Friday 05:00 Taipei
    assert sched.foreign_available_at(thursday, early_fetch) == published
    assert sched.foreign_available_at(thursday, taipei(26, 20)) == taipei(26, 20)
    # the shared rule min(fetch, publication): a same-day fetch before 21:00 keeps its time,
    # one after 21:00 is stamped with the documented publication time
    friday = date(2026, 11, 27)
    assert sched.foreign_available_at(friday, taipei(27, 22)) == taipei(27, 21)
    assert sched.foreign_available_at(friday, taipei(27, 17, 5)) == taipei(27, 17, 5)


async def test_a_snapshot_for_a_past_date_can_use_foreign_rows_fetched_later() -> None:
    repo, exchange = await seeded_repo(), FakeExchanges()
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=taipei(28, 9),
        attempts={},
        request_interval=0,
        tdcc_enabled=False,
        foreign_window=3,
    )
    rows = [r for r in repo.foreign_rows.values() if r.trading_date == date(2026, 11, 26)]
    assert rows and all(
        r.available_at == datetime(2026, 11, 26, 21, 0, tzinfo=sched.TAIPEI) for r in rows
    )
    seen = await repo.latest_foreign_holdings(datetime(2026, 11, 26, 22, 0, tzinfo=sched.TAIPEI))
    assert seen and all(h.trading_date == date(2026, 11, 26) for h in seen.values())
    assert (
        await repo.latest_foreign_holdings(datetime(2026, 11, 26, 20, 0, tzinfo=sched.TAIPEI)) == {}
    )


# --- foreign holding history backfill --------------------------------------------------------


class DatedExchanges(FakeExchanges):
    """Answers any requested day with that day's rows, except holidays (empty) and, while
    ``tpex_empty`` is set, TPEx (not published yet). Records the days asked per exchange."""

    def __init__(self, holidays: set[str] | None = None) -> None:
        super().__init__()
        self.holidays = holidays or set()
        self.tpex_empty = False
        self.twse_days: list[str] = []
        self.tpex_days: list[str] = []

    def _handle(self, request):
        url, params = request.url, request.url.params
        if url.host == "www.twse.com.tw":
            day = params["date"]
            self.twse_days.append(day)
            payload = {**twse_payload(), "date": day}
            empty = {"stat": "很抱歉，沒有符合條件的資料!"}
        elif url.host == "www.tpex.org.tw":
            roc = params["d"]
            day = f"{int(roc[:3]) + 1911}{roc[4:6]}{roc[7:9]}"
            self.tpex_days.append(day)
            table = {**tpex_payload()["tables"][0], "date": roc}
            payload = {"tables": [table], "stat": "ok"}
            empty = {"tables": [], "stat": "ok"}
        else:
            return super()._handle(request)
        key = f"{url.host}{url.path}"
        self.requests[key] += 1
        if key in self.fail:
            return httpx.Response(500)
        if day in self.holidays or (url.host == "www.tpex.org.tw" and self.tpex_empty):
            return httpx.Response(200, json=empty)
        return httpx.Response(200, json=payload)


def stock_day(day: date) -> MarketStockDay:
    return MarketStockDay(
        symbol="2330.TW",
        name="台積電",
        market="TW",
        trading_date=day,
        open=1,
        high=1,
        low=1,
        close=1,
        volume=1,
        turnover_value=1,
        source="twse_official",
        available_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


async def repo_with_sessions(*days: int) -> MemoryQuantRepository:
    repo = await seeded_repo()
    await repo.upsert_market_stock_days([stock_day(date(2026, 11, d)) for d in days])
    return repo


BACKFILL = dict(tdcc_enabled=False, request_interval=0, fetch_attempts=1)
ONE_DAY_ROWS = 4 + 6  # TWSE fixture keeps 4 common stocks, TPEx fixture 6


async def test_foreign_backfill_is_gradual_newest_first_and_resumable() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25, 24, 23), DatedExchanges()
    common = dict(
        BACKFILL, foreign_window=1, foreign_backfill_sessions=4, foreign_backfill_per_tick=2
    )
    saturday, attempts = taipei(28, 9), {}
    live = await sched.refresh_holders_data(
        repo, exchange, exchange, now=saturday, attempts=attempts, **common
    )
    assert exchange.twse_days == ["20261127"] and live[sched.FOREIGN_HOLDING] == ONE_DAY_ROWS
    first = await sched.refresh_holders_data(
        repo, exchange, exchange, now=saturday, attempts=attempts, **common
    )
    assert exchange.twse_days[1:] == ["20261126", "20261125"]  # newest first, two per tick
    assert first[sched.FOREIGN_HOLDING] == 2 * ONE_DAY_ROWS
    second = await sched.refresh_holders_data(
        repo, exchange, exchange, now=saturday, attempts=attempts, **common
    )
    assert exchange.twse_days[3:] == ["20261124"] and second[sched.FOREIGN_HOLDING] == ONE_DAY_ROWS
    # four sessions wanted (27, 26, 25, 24): 11-23 is never fetched, nothing is left to do
    assert (
        await sched.refresh_holders_data(
            repo, exchange, exchange, now=saturday, attempts=attempts, **common
        )
        == {}
    )
    assert exchange.twse_days == ["20261127", "20261126", "20261125", "20261124"]
    assert exchange.tpex_days == exchange.twse_days
    assert sched.FOREIGN_HOLDING not in attempts


async def test_foreign_backfill_is_off_by_default_and_waits_for_the_session_to_end() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25), DatedExchanges()
    common = dict(BACKFILL, foreign_window=1)
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(28, 9), attempts={}, **common
    )  # default 0: only the live window
    assert exchange.twse_days == ["20261127"]
    on = dict(common, foreign_backfill_sessions=5, foreign_backfill_per_tick=5)
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(30, 10), attempts={}, **on
    )  # Monday 10:00 is inside the trading session
    assert exchange.twse_days == ["20261127"]
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(30, 16), attempts={}, **on
    )
    assert exchange.twse_days == ["20261127", "20261126", "20261125"]
    off = await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=taipei(30, 16),
        attempts={},
        foreign_enabled=False,
        **dict(on, foreign_backfill_sessions=5),
    )
    assert off == {} and len(exchange.twse_days) == 3  # the foreign feed switch wins


async def test_foreign_backfill_rows_are_stamped_with_their_own_publication_time() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25), DatedExchanges()
    for _ in range(2):  # the live window first, then the backfill on the next pass
        await sched.refresh_holders_data(
            repo,
            exchange,
            exchange,
            now=taipei(30, 16),
            attempts={},
            foreign_window=1,
            foreign_backfill_sessions=3,
            foreign_backfill_per_tick=3,
            **BACKFILL,
        )
    wed = [r for r in repo.foreign_rows.values() if r.trading_date == date(2026, 11, 25)]
    assert wed and all(r.available_at == taipei(25, 21) for r in wed)
    after = await repo.latest_foreign_holdings(taipei(25, 22))
    assert after and all(h.trading_date == date(2026, 11, 25) for h in after.values())
    assert await repo.latest_foreign_holdings(taipei(25, 20)) == {}


async def test_foreign_backfill_leaves_window_days_to_the_live_loop() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25, 24, 23), DatedExchanges()
    await sched.refresh_holders_data(  # the live loop covers 11-27 on its own first
        repo, exchange, exchange, now=taipei(28, 9), attempts={}, foreign_window=1, **BACKFILL
    )
    wide = dict(
        BACKFILL, foreign_window=3, foreign_backfill_sessions=5, foreign_backfill_per_tick=5
    )
    for _ in range(2):  # 11-25..27 belong to the live loop now; then the backfill takes the rest
        await sched.refresh_holders_data(
            repo, exchange, exchange, now=taipei(28, 9), attempts={}, **wide
        )
    asked = Counter(exchange.twse_days)
    assert set(asked) == {f"202611{d}" for d in (27, 26, 25, 24, 23)}
    assert set(asked.values()) == {1}  # covered days are never fetched twice
    assert Counter(exchange.tpex_days) == asked


async def test_foreign_backfill_waits_for_a_pass_in_which_the_live_window_was_idle() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25), DatedExchanges()
    common = dict(
        BACKFILL, foreign_window=1, foreign_backfill_sessions=3, foreign_backfill_per_tick=5
    )
    attempts, now = {}, taipei(28, 9)
    await sched.refresh_holders_data(repo, exchange, exchange, now=now, attempts=attempts, **common)
    assert exchange.twse_days == ["20261127"]  # the live window fetched: no backfill request yet
    await sched.refresh_holders_data(repo, exchange, exchange, now=now, attempts=attempts, **common)
    assert exchange.twse_days == ["20261127", "20261126", "20261125"]


async def test_foreign_backfill_rests_after_finishing_and_looks_again_later() -> None:
    repo, exchange = await repo_with_sessions(27, 26), DatedExchanges()
    common = dict(
        BACKFILL, foreign_window=1, foreign_backfill_sessions=5, foreign_backfill_per_tick=5
    )
    listed = []
    original = repo.list_market_trading_dates

    async def spy(*args, **kwargs):
        listed.append(1)
        return await original(*args, **kwargs)

    repo.list_market_trading_dates = spy
    attempts, now = {}, taipei(28, 9)
    for _ in range(2):  # live window, then the backfill of 11-26
        await sched.refresh_holders_data(
            repo, exchange, exchange, now=now, attempts=attempts, **common
        )
    assert sched.FOREIGN_BACKFILL not in attempts and len(listed) == 1
    assert (
        await sched.refresh_holders_data(
            repo, exchange, exchange, now=now, attempts=attempts, **common
        )
        == {}
    )  # nothing left: the backfill rests
    assert attempts[sched.FOREIGN_BACKFILL] == now and len(listed) == 2
    await repo.upsert_market_stock_days([stock_day(date(2026, 11, 25))])
    exchange.twse_days.clear()
    soon = now + timedelta(minutes=5)  # within retry_after: no listing, no request
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=soon, attempts=attempts, **common
    )
    assert exchange.twse_days == [] and len(listed) == 2
    later = now + timedelta(minutes=11)
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=later, attempts=attempts, **common
    )
    assert exchange.twse_days == ["20261125"] and len(listed) == 3


async def test_foreign_backfill_empty_trading_day_is_given_up_after_a_few_days() -> None:
    # 11-26 has prices (it is a session) but both exchanges answer empty for it
    repo, exchange = await repo_with_sessions(27, 26, 25, 24), DatedExchanges({"20261126"})
    common = dict(
        BACKFILL, foreign_window=1, foreign_backfill_sessions=4, foreign_backfill_per_tick=1
    )

    async def run(now: datetime) -> None:
        await sched.refresh_holders_data(repo, exchange, exchange, now=now, attempts={}, **common)

    async def status(dataset: str) -> str | None:
        found = await repo.list_fetch_coverage(sched.SOURCE, dataset, "*", ["2026-11-26"])
        return found["2026-11-26"].status if found else None

    saturday = taipei(28, 9)
    for _ in range(4):  # live 11-27, then 11-26 (empty), 11-25 and 11-24 are filled meanwhile
        await run(saturday)
    assert exchange.twse_days == ["20261127", "20261126", "20261125", "20261124"]
    assert await status("foreign_holding_twse") is None  # not a holiday at once
    await run(saturday)  # asked once per calendar day: nothing more today
    assert exchange.twse_days.count("20261126") == 1
    await run(taipei(29, 9))
    assert (
        exchange.twse_days.count("20261126") == 2 and await status("foreign_holding_twse") is None
    )
    await run(taipei(30, 16))  # the third day it is asked: recorded as empty for both
    assert exchange.twse_days.count("20261126") == 3
    assert await status("foreign_holding_twse") == "empty"
    assert await status("foreign_holding_tpex") == "empty"
    await run(taipei(30, 16) + timedelta(days=1))
    assert exchange.twse_days.count("20261126") == 3  # given up: not asked again
    assert not any(r.trading_date == date(2026, 11, 26) for r in repo.foreign_rows.values())


async def test_foreign_backfill_failure_uses_its_own_key_and_retries_later() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25, 24), DatedExchanges()
    common = dict(
        BACKFILL,
        foreign_window=1,
        foreign_backfill_sessions=4,
        foreign_backfill_per_tick=3,
        retry_after=timedelta(hours=3),
    )
    attempts: dict = {}
    friday = taipei(27, 16)  # the live window is 11-26; today (11-27) is not published yet
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=taipei(27, 16),
        attempts=attempts,
        **dict(common, foreign_backfill_sessions=0),
    )
    exchange.twse_days.clear()
    exchange.tpex_days.clear()
    exchange.fail = {TWSE_KEY}
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=friday, attempts=attempts, **common
    )
    # the newest backfill day failed on TWSE: stop there, do not walk further back
    assert exchange.twse_days == ["20261125"] and exchange.tpex_days == ["20261125"]
    assert attempts == {sched.FOREIGN_BACKFILL: friday}
    # 17:05: the live window moves on to today and still runs; the backfill is throttled
    exchange.fail = set()
    exchange.twse_days.clear()
    exchange.tpex_days.clear()
    live = await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(27, 17, 5), attempts=attempts, **common
    )
    assert exchange.twse_days == ["20261127"] and live[sched.FOREIGN_HOLDING] == ONE_DAY_ROWS
    # after retry_after only the exchange that failed is asked again, then the next days follow
    exchange.twse_days.clear()
    exchange.tpex_days.clear()
    await sched.refresh_holders_data(
        repo, exchange, exchange, now=taipei(27, 23, 30), attempts=attempts, **common
    )
    assert exchange.twse_days == ["20261125", "20261124"]
    assert exchange.tpex_days == ["20261124"]
    assert sched.FOREIGN_HOLDING not in attempts  # the live window never failed


async def test_foreign_backfill_is_skipped_when_the_live_window_just_failed() -> None:
    repo, exchange = await repo_with_sessions(27, 26, 25), DatedExchanges()
    exchange.fail = {TWSE_KEY}
    attempts: dict = {}
    now = taipei(28, 9)
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=now,
        attempts=attempts,
        foreign_window=1,
        foreign_backfill_sessions=3,
        foreign_backfill_per_tick=3,
        **BACKFILL,
    )
    assert attempts == {sched.FOREIGN_HOLDING: now}
    assert exchange.twse_days == ["20261127"] and exchange.tpex_days == ["20261127"]
    # while the live window waits out the failure, the backfill does not ask either
    exchange.fail = set()
    exchange.twse_days.clear()
    exchange.tpex_days.clear()
    await sched.refresh_holders_data(
        repo,
        exchange,
        exchange,
        now=taipei(28, 9, 5),
        attempts=attempts,
        foreign_window=1,
        foreign_backfill_sessions=3,
        foreign_backfill_per_tick=3,
        **BACKFILL,
    )
    assert exchange.twse_days == [] and exchange.tpex_days == []


async def test_foreign_backfill_day_with_one_exchange_is_not_done_for_the_other() -> None:
    repo, exchange = await repo_with_sessions(26, 25), DatedExchanges()
    exchange.tpex_empty = True
    common = dict(
        BACKFILL, foreign_window=1, foreign_backfill_sessions=2, foreign_backfill_per_tick=1
    )
    day = "2026-11-26"

    async def run(now: datetime) -> None:
        exchange.twse_days.clear()
        exchange.tpex_days.clear()
        await sched.refresh_holders_data(repo, exchange, exchange, now=now, attempts={}, **common)

    await run(taipei(28, 9))  # live window 11-27: TWSE answers, TPEx not yet
    await run(taipei(28, 9))  # backfill 11-26: same
    assert exchange.twse_days == ["20261126"] and exchange.tpex_days == ["20261126"]
    assert await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_twse", "*", [day])
    assert not await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_tpex", "*", [day])
    assert not any(key[0].endswith(".TWO") for key in repo.foreign_rows)
    exchange.tpex_empty = False
    await run(taipei(28, 10))
    # a day that was already asked today is not asked again the same day: on to 11-25
    assert exchange.twse_days == ["20261125"] and exchange.tpex_days == ["20261125"]
    await run(taipei(29, 9))  # next day: the live window asks TPEx about 11-27 first ...
    assert exchange.twse_days == [] and exchange.tpex_days == ["20261127"]
    await run(taipei(29, 9))  # ... and the backfill then asks only TPEx about 11-26
    assert exchange.twse_days == [] and exchange.tpex_days == ["20261126"]
    assert await repo.list_fetch_coverage(sched.SOURCE, "foreign_holding_tpex", "*", [day])
    assert any(key[0].endswith(".TWO") for key in repo.foreign_rows)
