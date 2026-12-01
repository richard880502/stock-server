"""Whole-market institutional reports are stored for every stock, so no stock asks twice.

T86 (TWSE) and dailyTrade (TPEx) list every stock for a day; a per-stock job used to keep one
row and throw the rest away, so the next stock downloaded the same days again.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import httpx
from test_etf_support import DAY as REPORT_DAY
from test_etf_support import TPEX_PAYLOAD, TWSE_PAYLOAD

from quant_signal.application.data_sync import TpexDataSyncService, TwseDataSyncService
from quant_signal.application.market_sync import MarketSnapshotSyncService
from quant_signal.domain.models import InstitutionalFlow
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.tpex import TpexProvider
from quant_signal.infrastructure.providers.twse import TwseProvider

START, END = date(2026, 7, 6), date(2026, 7, 17)  # ten weekdays: more than the report cache holds
NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)
AFTER_REPORT_DAY = datetime(2026, 12, 5, 12, tzinfo=UTC)


def _t86_row(code: str, foreign_net: int) -> list[str]:
    row = ["0"] * 19
    row[0], row[1] = code, f"name {code}"
    row[2], row[3], row[4] = str(foreign_net + 5), "5", str(foreign_net)
    row[8], row[9], row[10] = "3", "1", "2"
    row[11], row[12], row[13], row[15], row[16] = "1", "4", "2", "1", "1"
    row[18] = str(foreign_net + 3)
    return row


def _tpex_row(code: str, foreign_net: int) -> list[str]:
    row = ["0"] * 24
    row[0], row[1] = code, f"name {code}"
    row[2], row[3], row[4] = str(foreign_net + 5), "5", str(foreign_net)
    row[11], row[12], row[13] = "3", "1", "2"
    row[20], row[21], row[22] = "4", "3", "1"
    row[23] = str(foreign_net + 3)
    return row


def _qfiis_row(code: str, ratio: str) -> list[str]:
    row = [""] * 8
    row[0], row[7] = code, ratio
    return row


def _twse(requests: list[str], *, quotes: bool = False) -> TwseProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        requests.append(name)
        if name == "T86":
            data = [_t86_row("2330", 10), _t86_row("2317", 20), _t86_row("00878", 7)]
            return httpx.Response(200, json={"stat": "OK", "data": data})
        if name == "MI_QFIIS":
            data = [_qfiis_row("2330", "71.5"), _qfiis_row("2317", "38.2")]
            return httpx.Response(200, json={"stat": "OK", "data": data})
        if quotes and name == "MI_INDEX":
            return httpx.Response(200, json=TWSE_PAYLOAD)
        return httpx.Response(200, json={"stat": "OK", "data": []})

    client = httpx.AsyncClient(
        base_url="https://www.twse.com.tw", transport=httpx.MockTransport(handler)
    )
    return TwseProvider(client=client, request_interval_seconds=0)


def _tpex(requests: list[str], *, quotes: bool = False) -> TpexProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        requests.append(name)
        if name == "dailyTrade":
            data = [_tpex_row("6488", 10), _tpex_row("5347", 20)]
            return httpx.Response(200, json={"tables": [{"data": data}]})
        if quotes and name == "dailyQuotes":
            return httpx.Response(200, json=TPEX_PAYLOAD)
        return httpx.Response(200, json={"tables": [{"data": []}]})

    client = httpx.AsyncClient(
        base_url="https://www.tpex.org.tw", transport=httpx.MockTransport(handler)
    )
    return TpexProvider(client=client, request_interval_seconds=0)


async def test_second_stock_reuses_the_whole_market_reports_of_the_first() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    service = TwseDataSyncService(repository, _twse(requests), clock=lambda: NOW)

    await service.sync_institutional_flows("2330.TW", start=START, end=END)
    after_first = list(requests)
    assert after_first.count("T86") == 10
    assert after_first.count("MI_QFIIS") == 7

    report = await service.sync_institutional_flows("2317.TW", start=START, end=END)

    assert requests == after_first  # not one more request to the exchange
    assert report.periods_fetched == 0 and report.periods_skipped == 10
    other = await repository.list_institutional_flows("2317.TW")
    assert len(other) == 10
    assert (other[0].foreign_net, other[0].foreign_buy, other[0].dealer_buy) == (20, 25, 5)
    # The first job's ownership report covered every stock for the newest seven sessions.
    assert [row.foreign_holding_ratio for row in other] == [None] * 3 + [38.2] * 7
    # ETFs (five-digit codes) are not stocks and stay out of the store.
    assert await repository.list_institutional_flows("00878.TW") == []


async def test_recent_days_are_refetched_but_settled_ones_are_not() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    service = TwseDataSyncService(repository, _twse(requests), clock=lambda: NOW)
    await service.sync_institutional_flows("2330.TW", start=START, end=END)
    requests.clear()

    # A day later another stock asks for two more sessions: only the days the first job
    # never stored are downloaded; 7/6-7/17 come from the first job's rows.
    later = NOW + timedelta(days=1)
    other = TwseDataSyncService(repository, _twse(requests), clock=lambda: later)
    await other.sync_institutional_flows("2317.TW", start=START, end=date(2026, 7, 21))

    assert requests.count("T86") == 2  # 7/20 and 7/21


async def test_a_day_stored_too_recently_to_be_final_is_asked_for_again() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    first = TwseDataSyncService(
        repository, _twse(requests), clock=lambda: datetime(2026, 7, 17, 20, tzinfo=UTC)
    )
    await first.sync_institutional_flows("2330.TW", start=END, end=END)
    requests.clear()

    # 7/17 was stored the evening it traded; the next morning it may still be revised.
    second = TwseDataSyncService(
        repository, _twse(requests), clock=lambda: datetime(2026, 7, 18, 8, tzinfo=UTC)
    )
    await second.sync_institutional_flows("2317.TW", start=END, end=END)

    assert requests.count("T86") == 1


async def test_tpex_second_stock_reuses_the_first_stocks_downloads() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    service = TpexDataSyncService(repository, _tpex(requests), clock=lambda: NOW)

    await service.sync_institutional_flows("6488.TWO", start=START, end=END)
    assert len(requests) == 10
    await service.sync_institutional_flows("5347.TWO", start=START, end=END)

    assert len(requests) == 10
    stored = await repository.list_institutional_flows("5347.TWO")
    assert len(stored) == 10 and stored[0].foreign_net == 20


async def test_daily_ingest_stores_every_stocks_gross_flows_and_later_jobs_reuse_them() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    async with _twse(requests, quotes=True) as twse:
        service = MarketSnapshotSyncService(
            repository, twse, market="TW", source="twse_official", clock=lambda: AFTER_REPORT_DAY
        )
        await service.sync(start=REPORT_DAY, end=REPORT_DAY)

    assert requests.count("T86") == 1
    for symbol, net in (("2330.TW", 10), ("2317.TW", 20)):
        (row,) = await repository.list_institutional_flows(symbol)
        assert (row.trading_date, row.foreign_net, row.foreign_buy) == (REPORT_DAY, net, net + 5)
        assert row.source == "twse_official"

    # A per-stock job for a day the ingest already stored does not download it again.
    requests.clear()
    later = TwseDataSyncService(repository, _twse(requests), clock=lambda: AFTER_REPORT_DAY)
    await later.sync_institutional_flows("2330.TW", start=REPORT_DAY, end=REPORT_DAY)
    assert "T86" not in requests


async def test_reused_rows_still_get_the_newest_sessions_holding_ratio() -> None:
    # Ten sessions stored without a ratio, as the daily ingest writes them.
    repository = MemoryQuantRepository()
    days = [
        START + timedelta(days=offset)
        for offset in range(12)
        if (START + timedelta(days=offset)).weekday() < 5
    ]
    await repository.upsert_institutional_flows(
        [
            InstitutionalFlow(
                symbol="2330.TW",
                trading_date=day,
                foreign_buy=15,
                foreign_sell=5,
                foreign_net=10,
                investment_trust_buy=0,
                investment_trust_sell=0,
                investment_trust_net=0,
                dealer_buy=0,
                dealer_sell=0,
                dealer_net=0,
                total_net=10,
                available_at=datetime.combine(day, time(10), tzinfo=UTC),
                source="twse_official",
            )
            for day in days
        ]
    )
    requests: list[str] = []
    service = TwseDataSyncService(repository, _twse(requests), clock=lambda: NOW)

    await service.sync_institutional_flows("2330.TW", start=START, end=END)

    # Only the ownership report of the newest seven sessions; no T86 again.
    assert requests == ["MI_QFIIS"] * 7
    stored = await repository.list_institutional_flows("2330.TW")
    assert [row.foreign_holding_ratio for row in stored] == [None] * 3 + [71.5] * 7
    # Once stored, a later job asks for nothing.
    requests.clear()
    await service.sync_institutional_flows("2330.TW", start=START, end=END)
    assert requests == []


async def test_tpex_daily_ingest_stores_every_stocks_gross_flows() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    async with _tpex(requests, quotes=True) as tpex:
        service = MarketSnapshotSyncService(
            repository, tpex, market="TWO", source="tpex_official", clock=lambda: AFTER_REPORT_DAY
        )
        await service.sync(start=REPORT_DAY, end=REPORT_DAY)

    for symbol, net in (("6488.TWO", 10), ("5347.TWO", 20)):
        (row,) = await repository.list_institutional_flows(symbol)
        assert (row.foreign_net, row.source) == (net, "tpex_official")


def _flow(symbol: str, ratio: float | None, day: date = START) -> InstitutionalFlow:
    return InstitutionalFlow(
        symbol=symbol,
        trading_date=day,
        foreign_buy=2,
        foreign_sell=1,
        foreign_net=1,
        investment_trust_buy=0,
        investment_trust_sell=0,
        investment_trust_net=0,
        dealer_buy=0,
        dealer_sell=0,
        dealer_net=0,
        total_net=1,
        foreign_holding_ratio=ratio,
        available_at=datetime.combine(day, time(7, 30), tzinfo=UTC),
        source="twse_official",
    )


async def test_a_row_without_a_ratio_never_erases_a_stored_ratio() -> None:
    repository = MemoryQuantRepository()
    await repository.upsert_institutional_flows([_flow("2330.TW", 71.5), _flow("2317.TW", None)])
    await repository.upsert_institutional_flows([_flow("2330.TW", None), _flow("2317.TW", 38.2)])

    (a,) = await repository.list_institutional_flows("2330.TW")
    (b,) = await repository.list_institutional_flows("2317.TW")
    assert (a.foreign_holding_ratio, b.foreign_holding_ratio) == (71.5, 38.2)

    await repository.upsert_institutional_flows([_flow("2330.TW", 72.0)])
    (a,) = await repository.list_institutional_flows("2330.TW")
    assert a.foreign_holding_ratio == 72.0


async def test_the_daily_ingest_does_not_wipe_ratios_a_stock_job_stored() -> None:
    requests: list[str] = []
    repository = MemoryQuantRepository()
    job = TwseDataSyncService(repository, _twse(requests), clock=lambda: AFTER_REPORT_DAY)
    await job.sync_institutional_flows("2330.TW", start=REPORT_DAY, end=REPORT_DAY)
    (before,) = await repository.list_institutional_flows("2317.TW")
    assert before.foreign_holding_ratio == 38.2

    async with _twse(requests, quotes=True) as twse:
        service = MarketSnapshotSyncService(
            repository, twse, market="TW", source="twse_official", clock=lambda: AFTER_REPORT_DAY
        )
        await service.sync(start=REPORT_DAY, end=REPORT_DAY)

    (after,) = await repository.list_institutional_flows("2317.TW")
    assert after.foreign_holding_ratio == 38.2
