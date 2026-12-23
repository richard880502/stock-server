"""Snapshot job, read service, REST routes and the worker hook (in-memory repository)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application import sync_jobs
from quant_signal.application.data_sync import DataSyncReport
from quant_signal.application.screener import (
    PRESETS,
    ScreenerQueryError,
    ScreenerService,
    ScreenerSnapshotService,
    ScreenFilter,
    analyst_view,
    refresh_screener,
)
from quant_signal.application.sync_jobs import process_next_job
from quant_signal.domain.fundamentals import ValuationDay
from quant_signal.domain.models import (
    ForeignHolding,
    MarketIndustry,
    MarketStockDay,
    MonthlyRevenue,
    RiskFlag,
    ShareholdingDistribution,
    SyncJobKind,
)
from quant_signal.domain.short_data import ShortLendingDay
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import screener as math
from quant_signal.quant.screener import VERSION

SESSIONS = 40


def _weekdays(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


LAST = date(2026, 11, 27)  # a Friday
DAYS = _weekdays(LAST, SESSIONS)


def _stock(
    symbol: str,
    *,
    drift: float = 0.0,
    net: int | None = 0,
    margin_step: int | None = None,
    turnover: float = 5e8,
    days: list[date] | None = None,
    net_from: date | None = None,
) -> list[MarketStockDay]:
    rows: list[MarketStockDay] = []
    previous = 100.0
    margin = 10_000
    for day in days or DAYS:
        close = round(previous * (1 + drift), 4)
        has_net = net is not None and (net_from is None or day >= net_from)
        rows.append(
            MarketStockDay(
                symbol=symbol,
                name=f"股{symbol[:4]}",
                market="TWO" if symbol.endswith(".TWO") else "TW",
                trading_date=day,
                open=close,
                high=close * 1.01,
                low=close * 0.99,
                close=close,
                volume=1_000_000,
                turnover_value=turnover,
                change=close - previous,
                foreign_net=net if has_net else None,
                trust_net=net if has_net else None,
                dealer_net=0 if has_net else None,
                total_net=(net * 2 if net else net) if has_net else None,
                margin_balance=margin if margin_step is not None else None,
                margin_change=margin_step,
                short_balance=500 if margin_step is not None else None,
                short_change=0 if margin_step is not None else None,
                available_at=datetime.combine(day, time(10), tzinfo=UTC),
                source="twse_official",
            )
        )
        margin += margin_step or 0
        previous = close
    return rows


@pytest.fixture
async def repository() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(
        [
            *_stock("1101.TW", drift=0.004, net=200_000, margin_step=-20),  # accumulating
            *_stock("2330.TW", drift=0.002, net=50_000, margin_step=10, turnover=9e10),
            *_stock("2412.TW", drift=-0.002, net=-80_000, margin_step=30),
            *_stock("3008.TW", drift=0.0, net=None),  # no institutional report at all
            *_stock("6488.TWO", drift=0.003, net=100_000, margin_step=-5),
            *_stock("8299.TWO", drift=0.001, net=10_000, turnover=1e6),  # illiquid
        ]
    )
    await repo.upsert_market_industries(
        [
            MarketIndustry(
                symbol=symbol,
                market="TWO" if symbol.endswith("TWO") else "TW",
                industry_code=code,
                industry_name=name,
                source="test",
                available_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
            for symbol, code, name in [
                ("1101.TW", "01", "水泥工業"),
                ("2330.TW", "24", "半導體業"),
                ("2412.TW", "26", "通信網路業"),
                ("6488.TWO", "24", "半導體業"),
            ]
        ]
    )
    await repo.upsert_monthly_revenue(
        [
            MonthlyRevenue(
                symbol="1101.TW",
                period="2026-10",
                revenue=100.0,
                yoy_pct=35.2,
                mom_pct=3.0,
                cumulative_yoy_pct=20.0,
                source="test",
                available_at=datetime(2026, 11, 10, tzinfo=UTC),
            ),
            MonthlyRevenue(
                symbol="2330.TW",
                period="2026-10",
                revenue=100.0,
                yoy_pct=10.0,
                mom_pct=1.0,
                cumulative_yoy_pct=12.0,
                source="test",
                available_at=datetime(2026, 11, 10, tzinfo=UTC),
            ),
        ]
    )
    await repo.upsert_risk_flags(
        [
            RiskFlag(
                symbol="2412.TW",
                kind="disposition",
                start_date=LAST - timedelta(days=3),
                end_date=LAST + timedelta(days=5),
                reason="test",
                source="test",
                available_at=datetime(2026, 11, 1, tzinfo=UTC),
            )
        ]
    )
    return repo


def _report() -> DataSyncReport:
    now = datetime(2026, 11, 27, 8, tzinfo=UTC)
    return DataSyncReport(
        provider="test",
        started_at=now,
        completed_at=now,
        requested_start=LAST,
        requested_end=LAST,
        bars_received=0,
        bars_inserted=0,
    )


def _snapshots(repo: MemoryQuantRepository, **kwargs) -> ScreenerSnapshotService:
    return ScreenerSnapshotService(repo, **kwargs)


async def _computed(repo: MemoryQuantRepository) -> MemoryQuantRepository:
    await _snapshots(repo).compute(LAST)
    return repo


# ------------------------------------------------------------------- snapshot job


async def test_build_returns_the_computed_rows_and_writes_nothing(repository) -> None:
    service = _snapshots(repository)
    built = await service.build(LAST)
    assert built is not None and len(built) > 0
    assert await repository.list_market_factors(LAST, VERSION) == []
    assert await repository.market_factor_state(VERSION, [LAST]) == {}
    # exactly what compute stores
    await service.compute(LAST)
    stored = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}
    assert {row.symbol for row in built} == set(stored)
    for row in built:
        assert stored[row.symbol].metrics == row.metrics
        assert stored[row.symbol].scores == row.scores
        assert stored[row.symbol].composite == row.composite
        assert stored[row.symbol].flags == row.flags


async def test_build_of_an_unpublishable_date_is_none_and_deletes_nothing(repository) -> None:
    await _snapshots(repository).compute(LAST)
    before = len(await repository.list_market_factors(LAST, VERSION))
    assert before > 0
    # one market has no rows on the next day: not publishable
    next_day = LAST + timedelta(days=3)
    await repository.upsert_market_stock_days(_stock("1101.TW", days=[next_day]))
    service = _snapshots(repository)
    assert await service.build(next_day) is None
    assert await service.build(date(2020, 1, 1)) is None
    assert len(await repository.list_market_factors(LAST, VERSION)) == before
    # compute still removes the stored snapshot of a date that stopped being publishable
    await repository.replace_market_factors(
        next_day, VERSION, (await repository.list_market_factors(LAST, VERSION))[:1]
    )
    assert await service.compute(next_day) == 0
    assert await repository.list_market_factors(next_day, VERSION) == []


def test_select_rows_applies_filters_sort_risk_and_limit() -> None:
    from types import SimpleNamespace

    from quant_signal.application.screener import select_rows

    def row(symbol, composite, ret, flags=()):
        return SimpleNamespace(
            symbol=symbol,
            composite=composite,
            scores={},
            metrics={"ret_20d": ret},
            flags=list(flags),
        )

    rows = [
        row("B", 50.0, 1.0),
        row("A", 50.0, 2.0),  # ties keep symbol order
        row("C", 90.0, -5.0),
        row("D", None, 3.0),  # no sort value: last
        row("E", 99.0, 4.0, ["disposition"]),
        row("F", 70.0, None),  # fails a bound on a missing value
    ]
    picked = select_rows(rows, filters=[{"key": "ret_20d", "min": -10}], sort="composite")
    assert [r.symbol for r in picked] == ["C", "A", "B", "D"]
    assert [r.symbol for r in select_rows(rows, sort="composite", limit=2, exclude_risk=False)] == [
        "E",
        "C",
    ]
    assert [r.symbol for r in select_rows(rows, sort="composite", order="asc", limit=2)] == [
        "A",
        "B",
    ]
    counted: list[int] = []
    select_rows(rows, sort="composite", limit=1, offset=1, count=counted)
    assert counted == [5]


async def test_compute_writes_one_row_per_traded_stock_with_industry_flags_and_revenue(
    repository,
) -> None:
    written = await _snapshots(repository).compute(LAST)
    rows = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}

    assert written == len(rows) == 6
    assert rows["2330.TW"].industry_name == "半導體業"
    assert rows["8299.TWO"].industry_code is None
    assert rows["2412.TW"].flags == ["disposition"] and "處置股" in rows["2412.TW"].highlights
    assert rows["1101.TW"].metrics["revenue_yoy_pct"] == 35.2
    assert rows["1101.TW"].metrics["revenue_period"] == "2026-10"
    assert rows["3008.TW"].metrics["revenue_yoy_pct"] is None
    assert rows["1101.TW"].flow_through == LAST
    assert rows["3008.TW"].flow_through == LAST  # market-level: other TW stocks reported
    assert rows["1101.TW"].avg_turnover_20d == pytest.approx(5e8)
    assert rows["1101.TW"].change_pct == pytest.approx(0.4, abs=1e-3)


async def test_missing_reports_are_none_not_zero(repository) -> None:
    await _snapshots(repository).compute(LAST)
    rows = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}
    quiet = rows["3008.TW"]
    assert quiet.metrics["total_net_20d"] is None
    assert quiet.metrics["margin_change_20d_pct"] is None
    assert quiet.scores["flow"] is None
    assert quiet.metrics["ret_60d"] is None  # only 40 sessions of history


async def test_scores_rank_the_accumulating_stock_above_the_selling_one(repository) -> None:
    await _snapshots(repository).compute(LAST)
    rows = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}
    assert rows["1101.TW"].scores["flow"] > rows["2330.TW"].scores["flow"]
    assert rows["2330.TW"].scores["flow"] > rows["2412.TW"].scores["flow"]
    assert rows["1101.TW"].composite > rows["2412.TW"].composite
    assert rows["1101.TW"].metrics["chip_transfer_20d"] is True
    assert rows["2412.TW"].metrics["chip_transfer_20d"] is False
    assert "法人買、融資退" in rows["1101.TW"].highlights


async def test_compute_is_idempotent_and_replaces_the_date(repository) -> None:
    service = _snapshots(repository)
    await service.compute(LAST)
    first = {r.symbol: r.composite for r in await repository.list_market_factors(LAST, VERSION)}
    await service.compute(LAST)
    second = await repository.list_market_factors(LAST, VERSION)
    assert len(second) == 6
    assert {r.symbol: r.composite for r in second} == first


async def test_snapshot_for_a_date_uses_only_history_up_to_that_date(repository) -> None:
    earlier = DAYS[-6]
    await _snapshots(repository).compute(earlier)
    rows = {r.symbol: r for r in await repository.list_market_factors(earlier, VERSION)}
    assert rows["1101.TW"].metrics["sessions"] == SESSIONS - 5
    assert rows["1101.TW"].trading_date == earlier
    assert rows["1101.TW"].close < 100 * 1.004 ** (SESSIONS - 4)  # not the later close


async def test_stock_not_traded_on_the_date_or_too_young_is_left_out(repository) -> None:
    await repository.upsert_market_stock_days(_stock("9999.TW", days=DAYS[-10:]))  # 10 sessions
    await repository.upsert_market_stock_days(_stock("9998.TW", days=DAYS[:-1]))  # delisted
    await _snapshots(repository).compute(LAST)
    symbols = {r.symbol for r in await repository.list_market_factors(LAST, VERSION)}
    assert "9999.TW" not in symbols and "9998.TW" not in symbols


async def test_flow_through_is_the_newest_reported_date_per_market(repository) -> None:
    # TW: report missing for the last session
    rows = [
        r.model_copy(update={"foreign_net": None, "trust_net": None, "total_net": None})
        if r.trading_date == LAST
        else r
        for r in list(repository.market_stock_days.values())
        if r.market == "TW"
    ]
    await repository.upsert_market_stock_days(rows)
    await _snapshots(repository).compute(LAST)
    by_symbol = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}
    assert by_symbol["1101.TW"].flow_through == DAYS[-2]
    assert by_symbol["6488.TWO"].flow_through == LAST
    # the window ends on the last reported session
    assert by_symbol["1101.TW"].metrics["foreign_streak"] == SESSIONS - 1


async def test_retention_prunes_old_dates(repository) -> None:
    service = _snapshots(repository, retention_sessions=2)
    for day in DAYS[-3:]:
        await service.compute(day)
    kept = sorted({d for (_, d) in repository.market_factors})
    assert kept == DAYS[-2:]


async def test_refresh_backfills_first_then_only_new_dates(repository) -> None:
    service = _snapshots(repository, backfill_sessions=3)
    assert await service.refresh() == DAYS[-3:]
    # nothing new: just rebuild the newest date (later reports may have arrived)
    assert await service.refresh() == [LAST]
    assert await service.refresh(recompute_latest=False) == []

    repository.market_factors.pop((VERSION, LAST))
    assert await service.refresh(recompute_latest=False) == [LAST]


async def test_refresh_on_an_empty_database_does_nothing() -> None:
    assert await _snapshots(MemoryQuantRepository()).refresh() == []


async def test_refresh_screener_swallows_failures_and_honours_the_switch(
    repository, monkeypatch
) -> None:
    assert (
        await refresh_screener(
            repository, enabled=False, retention_sessions=60, backfill_sessions=5
        )
        == []
    )

    async def boom(self, trading_date):
        raise RuntimeError("db down")

    monkeypatch.setattr(ScreenerSnapshotService, "compute", boom)
    assert (
        await refresh_screener(repository, enabled=True, retention_sessions=60, backfill_sessions=5)
        == []
    )


# ------------------------------------------------------------------- worker hook


async def test_market_job_completion_triggers_the_hook_only_after_the_last_job(
    monkeypatch,
) -> None:
    async def fake_job(job, repository, twse, tpex, *, today=None):
        return _report()

    monkeypatch.setattr(sync_jobs, "run_sync_job", fake_job)
    repo = MemoryQuantRepository()
    await repo.enqueue_sync_job(SyncJobKind.MARKET, "TW", lookback_days=7)
    await repo.enqueue_sync_job(SyncJobKind.MARKET, "TWO", lookback_days=7)
    calls: list[int] = []

    async def hook(repository) -> None:
        calls.append(1)

    outcomes = [
        await process_next_job(repo, None, None, max_attempts=3, after_market_sync=hook)  # type: ignore[arg-type]
        for _ in range(2)
    ]
    assert outcomes == [True, True]
    assert calls == [1]


async def test_a_failing_hook_never_fails_the_sync_job(monkeypatch) -> None:
    async def fake_job(job, repository, twse, tpex, *, today=None):
        return _report()

    monkeypatch.setattr(sync_jobs, "run_sync_job", fake_job)
    repo = MemoryQuantRepository()
    job, _ = await repo.enqueue_sync_job(SyncJobKind.MARKET, "TW", lookback_days=7)

    async def hook(repository) -> None:
        raise RuntimeError("factor failure")

    outcome = await process_next_job(
        repo,
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        max_attempts=3,
        after_market_sync=hook,
    )
    assert outcome is True
    assert repo.sync_jobs[job.id].status.value == "completed"


async def test_symbol_jobs_do_not_trigger_the_hook(monkeypatch) -> None:
    async def fake_job(job, repository, twse, tpex, *, today=None):
        return _report()

    monkeypatch.setattr(sync_jobs, "run_sync_job", fake_job)
    repo = MemoryQuantRepository()
    await repo.enqueue_sync_job(SyncJobKind.SYMBOL, "2330.TW")
    calls: list[int] = []

    async def hook(repository) -> None:
        calls.append(1)

    await process_next_job(repo, None, None, max_attempts=3, after_market_sync=hook)  # type: ignore[arg-type]
    assert calls == []


# ------------------------------------------------------------------ read service


async def test_screen_sorts_filters_and_paginates(repository) -> None:
    await _computed(repository)
    service = ScreenerService(repository)

    everything = await service.screen(exclude_risk=False)
    assert everything.universe == 6 and everything.matched == 6
    assert everything.data_through == LAST and everything.snapshot_pending is False
    assert [e.rank for e in everything.entries] == [1, 2, 3, 4, 5, 6]
    composites = [e.composite for e in everything.entries if e.composite is not None]
    assert composites == sorted(composites, reverse=True)

    default = await service.screen()
    assert "2412.TW" not in {e.symbol for e in default.entries}  # disposition excluded

    tw = await service.screen(market="TWO")
    assert {e.market for e in tw.entries} == {"TWO"} and tw.universe == 2

    page = await service.screen(limit=2, offset=1, exclude_risk=False)
    assert [e.rank for e in page.entries] == [2, 3] and page.matched == 6

    ascending = await service.screen(sort="flow", order="asc", exclude_risk=False)
    flows = [e.scores["flow"] for e in ascending.entries if e.scores["flow"] is not None]
    assert flows == sorted(flows)
    # stocks without the sort value go last whatever the direction
    assert ascending.entries[-1].scores["flow"] is None


async def test_bounds_flags_industry_and_text_filters(repository) -> None:
    await _computed(repository)
    service = ScreenerService(repository)

    liquid = await service.screen(
        filters=[ScreenFilter(key="avg_turnover_20d", min=1e8)], exclude_risk=False
    )
    assert "8299.TWO" not in {e.symbol for e in liquid.entries}

    revenue = await service.screen(filters=[ScreenFilter(key="revenue_yoy_pct", min=20)])
    assert [e.symbol for e in revenue.entries] == ["1101.TW"]

    ranged = await service.screen(filters=[ScreenFilter(key="ret_20d", min=-100, max=0.01)])
    assert all(e.metrics["ret_20d"] <= 0.01 for e in ranged.entries)  # None never matches

    chips = await service.screen(flags=["chip_transfer_20d"])
    assert {e.symbol for e in chips.entries} == {"1101.TW", "6488.TWO"}

    semis = await service.screen(industries=["24"])
    assert {e.symbol for e in semis.entries} == {"2330.TW", "6488.TWO"}

    named = await service.screen(q="2330")
    assert [e.symbol for e in named.entries] == ["2330.TW"]


async def test_presets_apply_their_filters_and_explicit_params_override(repository) -> None:
    await _computed(repository)
    service = ScreenerService(repository)

    money = await service.screen(preset="money_flow")
    assert money.preset == "money_flow" and money.sort == "flow"
    assert "8299.TWO" not in {e.symbol for e in money.entries}  # liquidity floor 2e7
    assert all(e.metrics["inst_flow_ratio_20d"] > 0 for e in money.entries)

    # an explicit bound for the same key replaces the preset's own
    relaxed = await service.screen(
        preset="money_flow", filters=[ScreenFilter(key="avg_turnover_20d", min=0)]
    )
    assert "8299.TWO" in {e.symbol for e in relaxed.entries}
    resorted = await service.screen(preset="money_flow", sort="composite", order="asc")
    assert resorted.sort == "composite" and resorted.order == "asc"

    revenue = await service.screen(preset="revenue_growth")
    assert [e.symbol for e in revenue.entries] == ["1101.TW"]
    transfer = await service.screen(preset="chip_transfer")
    assert {e.symbol for e in transfer.entries} == {"1101.TW", "6488.TWO"}


async def test_unknown_keys_are_rejected(repository) -> None:
    await _computed(repository)
    service = ScreenerService(repository)
    for kwargs in (
        {"preset": "nope"},
        {"sort": "nope"},
        {"filters": [ScreenFilter(key="nope", min=1)]},
        {"flags": ["ret_20d"]},
    ):
        with pytest.raises(ScreenerQueryError):
            await service.screen(**kwargs)


async def test_no_snapshot_reports_pending_with_no_entries() -> None:
    result = await ScreenerService(MemoryQuantRepository()).screen()
    assert result.snapshot_pending is True and result.data_through is None
    assert result.entries == [] and result.universe == 0 and result.notice is None
    assert (await ScreenerService(MemoryQuantRepository()).screen(as_of=LAST)).notice is None
    factors = await ScreenerService(MemoryQuantRepository()).stock("2330.TW")
    assert factors.entry is None and factors.data_through is None


async def test_as_of_picks_the_latest_snapshot_on_or_before_it(repository) -> None:
    service = _snapshots(repository)
    await service.compute(DAYS[-3])
    await service.compute(LAST)
    reader = ScreenerService(repository)
    assert (await reader.screen(as_of=DAYS[-2])).data_through == DAYS[-3]
    assert (await reader.screen()).data_through == LAST
    old = await reader.screen(as_of=DAYS[0])  # snapshots exist, none that old
    assert old.snapshot_pending is False and old.data_through is None and old.entries == []
    assert old.notice == "這個日期超出選股資料的保留範圍（最近 60 個交易日）"
    assert (await reader.screen()).notice is None
    assert (await reader.stock("2330", as_of=DAYS[0])).notice == old.notice


async def test_stock_factors_returns_the_entry_or_null(repository) -> None:
    await _computed(repository)
    service = ScreenerService(repository)
    found = await service.stock("2330")
    assert found.symbol == "2330.TW" and found.entry is not None
    assert found.entry.symbol == "2330.TW" and found.universe == 6
    assert found.data_through == LAST and found.flow_through == LAST
    assert found.entry.rank is not None and found.entry.rank >= 1
    missing = await service.stock("0000.TW")
    assert missing.entry is None and missing.universe == 6


async def test_meta_lists_factors_metrics_presets_and_industries(repository) -> None:
    await _computed(repository)
    meta = await ScreenerService(repository).meta()
    assert meta["version"] == VERSION
    factors = {f["key"]: f for f in meta["factors"]}
    assert set(factors) == {
        "composite",
        "momentum",
        "trend",
        "flow",
        "accumulation",
        "fundamental",
        "value",
        "stability",
        "potential",
        "surprise",
        "chips",
    }
    assert factors["flow"]["inputs"][0] == {"key": "inst_flow_ratio_20d", "weight": 0.255}
    assert factors["flow"]["kind"] == "score" and factors["flow"]["group"] == "score"
    keys = {m["key"] for m in meta["metrics"]}
    assert {"inst_flow_ratio_20d", "trend_aligned", "cmf_20", "revenue_yoy_pct"} <= keys
    assert [g["key"] for g in meta["groups"]][0] == "score"
    presets = {p["key"]: p for p in meta["presets"]}
    assert list(presets) == [
        "balanced",
        "potential",
        "potential_early",
        "money_flow",
        "quiet_accumulation",
        "big_holder_increase",
        "momentum",
        "revenue_growth",
        "revenue_surprise",
        "chip_momentum",
        "value_yield",
        "earnings_growth",
        "sbl_high_inst_buy",
        "futures_oi_up",
        "chip_transfer",
        "stable",
    ]
    assert "holders" in [g["key"] for g in meta["groups"]]
    assert {"key": "big_holder_pct_change", "weight": 0.25} in factors["accumulation"]["inputs"]
    assert {"key": "retail_holders_change_pct", "weight": 0.1, "invert": True} in (
        factors["accumulation"]["inputs"]
    )
    assert "big_holder_pct_change" in presets["quiet_accumulation"]["columns"]
    assert all(
        f["key"] != "big_holder_pct_change" for f in presets["quiet_accumulation"]["filters"]
    )
    tiers = {key: preset["tier"] for key, preset in presets.items()}
    assert {k for k, t in tiers.items() if t == "recommended"} == {
        "revenue_surprise",
        "chip_momentum",
    }
    assert {k for k, t in tiers.items() if t == "data"} == {
        "big_holder_increase",
        "sbl_high_inst_buy",
        "futures_oi_up",
        "chip_transfer",
    }
    assert set(tiers.values()) == {"recommended", "other", "data"}
    assert presets["balanced"]["label"] == "多因子參考分（非推薦）"
    for key in ("potential", "potential_early"):
        assert "長期回測輸給平均" in presets[key]["description"]
    assert presets["balanced"]["filters"] == [{"key": "avg_turnover_20d", "min": 20000000}]
    assert presets["potential"]["label"] == "潛力股" and presets["potential"]["sort"] == "potential"
    assert presets["potential"]["filters"] == [
        {"key": "inst_flow_ratio_60d", "min": 0.0001},
        {"key": "revenue_yoy_3m_pct", "min": 0.0001},
        {"key": "avg_turnover_20d", "min": 20000000},
    ]
    early = presets["potential_early"]
    assert early["label"] == "潛力股・近月未漲" and early["sort"] == "potential"
    assert early["filters"] == [
        *presets["potential"]["filters"][:2],
        {"key": "ret_20d", "min": -8, "max": 8},
        {"key": "avg_turnover_20d", "min": 20000000},
    ]
    assert factors["potential"]["label"] == "潛力（法人連續買、營收走高）"
    assert factors["potential"]["short"] == "潛力"
    for preset in presets.values():
        for column in preset["columns"]:
            assert column in keys or column in factors
        assert preset["sort"] in keys | set(factors)
    assert {"code": "24", "name": "半導體業", "count": 2} in meta["industries"]


async def test_analyst_view_trims_to_scores_highlights_and_chosen_metrics(repository) -> None:
    await _computed(repository)
    result = await ScreenerService(repository).screen(preset="money_flow", limit=2)
    payload = analyst_view(result, ["total_net_20d", "not_a_metric"])
    entry = payload["entries"][0]
    assert set(entry["metrics"]) == {"total_net_20d"}
    assert {"scores", "highlights", "composite", "symbol"} <= set(entry)
    assert "close" in entry and "ma20_gap_pct" not in entry["metrics"]
    assert "非投資建議" in payload["note"]


# --------------------------------------------------------------------------- REST


@pytest.fixture
def client(repository):
    async def override():
        return repository

    app.dependency_overrides[get_repository] = override
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


async def test_rest_routes_return_the_contract_shapes(repository, client) -> None:
    await _computed(repository)

    meta = client.get("/api/v1/market/screener/meta")
    assert meta.status_code == 200
    assert {"version", "factors", "metrics", "groups", "presets", "industries"} <= set(meta.json())

    response = client.get(
        "/api/v1/market/screener",
        params=[
            ("preset", "money_flow"),
            ("f", "ret_20d::"),
            ("f", "revenue_yoy_pct:20:"),
            ("limit", "5"),
        ],
    )
    assert response.status_code == 200
    body = response.json()
    assert {
        "version",
        "market",
        "as_of",
        "data_through",
        "flow_through",
        "preset",
        "sort",
        "order",
        "universe",
        "matched",
        "limit",
        "offset",
        "snapshot_pending",
        "entries",
    } <= set(body)
    assert body["data_through"] == LAST.isoformat() and body["preset"] == "money_flow"
    assert [e["symbol"] for e in body["entries"]] == ["1101.TW"]
    entry = body["entries"][0]
    assert {
        "rank",
        "symbol",
        "name",
        "market",
        "industry_code",
        "industry_name",
        "close",
        "change_pct",
        "avg_turnover_20d",
        "composite",
        "scores",
        "metrics",
        "highlights",
        "flags",
    } == set(entry)
    assert set(entry["scores"]) == {
        "momentum",
        "trend",
        "flow",
        "accumulation",
        "fundamental",
        "value",
        "stability",
        "potential",
        "surprise",
        "chips",
    }

    ranged = client.get(
        "/api/v1/market/screener",
        params=[("f", "ret_20d:-100:100"), ("flag", "chip_transfer_20d"), ("industry", "24")],
    )
    assert [e["symbol"] for e in ranged.json()["entries"]] == ["6488.TWO"]

    single = client.get("/api/v1/stocks/2330.TW/factors")
    assert single.status_code == 200
    assert single.json()["entry"]["symbol"] == "2330.TW"
    assert {"universe", "data_through", "flow_through"} <= set(single.json())
    assert client.get("/api/v1/stocks/0000.TW/factors").json()["entry"] is None


async def test_rest_rejects_bad_input_with_422(repository, client) -> None:
    await _computed(repository)
    for params in (
        {"f": "ret_20d:nan:2"},
        {"f": "ret_20d:1:inf"},
        {"f": "ret_20d:-Infinity:"},
        {"sort": "nope"},
        {"f": "nope:1:2"},
        {"f": "ret_20d:abc:2"},
        {"f": "ret_20d"},
        {"flag": "ret_20d"},
        {"preset": "nope"},
        {"limit": "500"},
        {"market": "XX"},
    ):
        assert client.get("/api/v1/market/screener", params=params).status_code == 422, params


def test_rest_before_any_snapshot_is_pending(client) -> None:
    body = client.get("/api/v1/market/screener").json()
    assert body["snapshot_pending"] is True and body["entries"] == []
    assert body["data_through"] is None


# -------------------------------------------------------------------- migration


def test_migration_0016_matches_the_orm_table() -> None:
    import importlib.util
    from pathlib import Path

    import sqlalchemy as sa

    from quant_signal.infrastructure.db.models import Base

    path = Path(__file__).parent.parent / "migrations/versions/0016_market_factor_daily.py"
    spec = importlib.util.spec_from_file_location("migration_0016", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    assert module.revision == "0016_market_factor_daily"
    assert module.down_revision == "0015_market_events"

    created: dict[str, list] = {}
    indexes: dict[str, tuple] = {}

    class Recorder:
        def create_table(self, name, *items):
            created[name] = list(items)

        def create_index(self, name, table, columns):
            indexes[name] = (table, tuple(columns))

    module.op = Recorder()
    module.upgrade()
    orm = Base.metadata.tables["market_factor_daily"]
    columns = {i.name: i for i in created["market_factor_daily"] if isinstance(i, sa.Column)}
    assert set(columns) == {c.name for c in orm.columns}
    for column in orm.columns:
        assert type(columns[column.name].type) is type(column.type), column.name
        assert columns[column.name].nullable == column.nullable or column.primary_key
    pk = next(i for i in created["market_factor_daily"] if isinstance(i, sa.PrimaryKeyConstraint))
    assert list(pk._pending_colargs) == [c.name for c in orm.primary_key.columns]
    assert indexes == {
        index.name: ("market_factor_daily", tuple(c.name for c in index.columns))
        for index in orm.indexes
    }


# ------------------------------------------------------------------- holder metrics


def _tdcc(
    symbol: str, data_date: date, pct400: float, retail: int, *, at: datetime
) -> ShareholdingDistribution:
    return ShareholdingDistribution(
        symbol=symbol,
        data_date=data_date,
        total_holders=1000,
        total_shares=10_000_000,
        holders_ge400=10,
        pct_ge400=pct400,
        holders_ge1000=5,
        pct_ge1000=pct400 / 2,
        retail_holders=retail,
        retail_pct=10.0,
        source="test",
        available_at=at,
    )


def _foreign(symbol: str, shares: int, pct: float, day: date = LAST) -> ForeignHolding:
    return ForeignHolding(
        symbol=symbol,
        trading_date=day,
        shares_outstanding=shares,
        foreign_shares=int(shares * pct / 100),
        foreign_holding_pct=pct,
        source="test",
        available_at=datetime.combine(day, time(11), tzinfo=UTC),
    )


async def _with_holders(repository: MemoryQuantRepository) -> MemoryQuantRepository:
    week1, week2 = date(2026, 11, 13), date(2026, 11, 20)
    seen = datetime(2026, 11, 21, tzinfo=UTC)
    await repository.upsert_shareholding_distribution(
        [
            _tdcc("1101.TW", week1, 40.0, 1000, at=seen - timedelta(days=7)),
            _tdcc("1101.TW", week2, 41.5, 970, at=seen),
            # published after the snapshot date: must not be used
            _tdcc("1101.TW", date(2026, 11, 27), 99.0, 1, at=datetime(2026, 11, 28, 2, tzinfo=UTC)),
            _tdcc("2330.TW", week2, 70.0, 500, at=seen),  # a single week: no comparison
        ]
    )
    await repository.upsert_foreign_holding(
        [_foreign("1101.TW", 200_000_000, 42.3), _foreign("2330.TW", 0, 70.0)]
    )
    return repository


async def test_snapshot_holder_metrics_are_point_in_time_and_hand_computed(repository) -> None:
    await _with_holders(repository)
    await _snapshots(repository).compute(LAST)
    rows = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}

    cement = rows["1101.TW"].metrics
    assert cement["big_holder_pct"] == 41.5 and cement["whale_pct"] == 20.75
    assert cement["big_holder_pct_change"] == pytest.approx(1.5)
    assert cement["whale_pct_change"] == pytest.approx(0.75)
    assert cement["retail_holders_change_pct"] == pytest.approx(-3.0)  # (970 - 1000) / 1000
    assert cement["holders_weeks_span"] == 7
    assert cement["holders_data_date"] == "2026-11-20"
    assert cement["foreign_holding_pct"] == 42.3
    close = rows["1101.TW"].close
    assert cement["market_cap"] == pytest.approx(200_000_000 * close, rel=1e-4)
    # 20 sessions x 1,000,000 shares / 200,000,000 shares
    assert cement["turnover_rate_20d"] == pytest.approx(10.0)
    # foreign + trust 200,000 each, total 400,000 shares/day over 20 days = 8,000,000 shares
    assert cement["inst_flow_to_shares_20d"] == pytest.approx(4.0)
    assert cement["inst_flow_to_shares_60d"] is None  # only 40 sessions of history
    assert "400 張以上大戶持股 1 週增 1.5 個百分點" in math.build_highlights(cement, [], limit=20)

    single = rows["2330.TW"].metrics
    assert single["big_holder_pct"] == 70.0 and single["big_holder_pct_change"] is None
    assert single["retail_holders_change_pct"] is None and single["holders_weeks_span"] is None
    assert single["market_cap"] is None and single["turnover_rate_20d"] is None  # zero shares
    assert single["inst_flow_to_shares_20d"] is None

    bare = rows["6488.TWO"].metrics  # no TDCC row, no foreign row
    for key in (
        "big_holder_pct",
        "whale_pct",
        "big_holder_pct_change",
        "retail_holders_change_pct",
        "holders_data_date",
        "foreign_holding_pct",
        "market_cap",
        "turnover_rate_20d",
        "inst_flow_to_shares_20d",
    ):
        assert bare[key] is None
    # (accumulation needs 60 sessions of flow; this fixture has 40 - covered in the math tests)
    assert rows["6488.TWO"].scores["flow"] is not None


async def test_big_holder_increase_preset(repository) -> None:
    service = ScreenerService(repository)
    await _computed(repository)
    empty = await service.screen(preset="big_holder_increase")
    assert empty.matched == 0 and empty.snapshot_pending is False  # no TDCC history yet
    # no stock has the metric the preset needs yet: the UI can say "still accumulating"
    needs = next(p for p in PRESETS if p["key"] == "big_holder_increase")["requires"]
    assert needs[0] == "big_holder_pct_change"
    assert "big_holder_pct_change" in empty.unavailable_metrics
    assert "ret_20d" not in empty.unavailable_metrics  # computed for every stock

    await _with_holders(repository)
    await _computed(repository)
    result = await service.screen(preset="big_holder_increase")
    assert "big_holder_pct_change" not in result.unavailable_metrics  # some stock has it now
    assert [e.symbol for e in result.entries] == ["1101.TW"]
    assert result.entries[0].metrics["big_holder_pct_change"] == pytest.approx(1.5)
    description = next(p for p in PRESETS if p["key"] == "big_holder_increase")["description"]
    assert "週" in description and "2026-11-20" in description


# ------------------------------------------------- review fixes: sessions, half markets, wording

NEXT_DAY = date(2026, 11, 30)  # the Monday after LAST


def _day_rows(symbols: list[str], day: date) -> list[MarketStockDay]:
    return [row for symbol in symbols for row in _stock(symbol, days=[day])]


async def _add_rows(repo: MemoryQuantRepository, rows: list[MarketStockDay]) -> None:
    """A new session whose rows continue each stock's price path."""
    await repo.upsert_market_stock_days(rows)


async def test_thin_stock_is_measured_over_market_sessions(repository) -> None:
    traded = [d for i, d in enumerate(DAYS) if (len(DAYS) - 1 - i) % 5 == 0]
    await repository.upsert_market_stock_days(_stock("7777.TW", turnover=3e7, days=traded))
    await repository.upsert_market_stock_days(_stock("7778.TW", turnover=3e7, days=DAYS[-25:]))
    await _snapshots(repository).compute(LAST)
    rows = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}
    thin = rows["7777.TW"]
    assert thin.avg_turnover_20d == pytest.approx(4 * 3e7 / 20)  # not 3e7
    assert thin.metrics["traded_days_20d"] == 4
    assert thin.metrics["sessions"] == len(DAYS) - traded_start(traded)
    assert rows["7778.TW"].metrics["sessions"] == 25  # new listing: no padding before it
    assert rows["1101.TW"].metrics["traded_days_20d"] == 20
    # no-trade sessions carry the price and zero the return: no phantom volatility
    assert thin.metrics["volatility_20d"] is not None


def traded_start(traded: list[date]) -> int:
    return DAYS.index(traded[0])


async def test_no_trade_session_is_zero_flow_when_the_report_exists(repository) -> None:
    traded = DAYS[-30::3]  # keep the last session; every third day
    traded = [*traded, LAST] if LAST not in traded else traded
    await repository.upsert_market_stock_days(_stock("7777.TW", net=1000, days=traded))
    await _snapshots(repository).compute(LAST)
    thin = {r.symbol: r for r in await repository.list_market_factors(LAST, VERSION)}["7777.TW"]
    # 20 sessions: 7 reports of 2000 shares (total = 2 * net) -> 14 lots; gaps count as 0
    reported_days = [d for d in DAYS[-20:] if d in traded]
    assert thin.metrics["total_net_20d"] == pytest.approx(len(reported_days) * 2.0)
    assert thin.metrics["inst_buy_days_20d"] == pytest.approx(len(reported_days) / 20 * 100)


async def test_half_market_day_is_not_published_and_the_previous_snapshot_stays(
    repository,
) -> None:
    service = _snapshots(repository)
    await service.compute(LAST)
    await _add_rows(repository, _day_rows(["1101.TW", "2330.TW", "2412.TW", "3008.TW"], NEXT_DAY))
    assert await service.compute(NEXT_DAY) == 0  # TW only
    assert (VERSION, NEXT_DAY) not in repository.market_factors
    assert await repository.latest_market_factor_date(VERSION) == LAST
    assert await service.refresh(recompute_latest=False) == []
    assert await service.refresh() == []  # forced rebuild of the newest date still skips it
    assert (await ScreenerService(repository).screen()).data_through == LAST

    await _add_rows(repository, _day_rows(["6488.TWO", "8299.TWO"], NEXT_DAY))
    assert await service.refresh(recompute_latest=False) == [NEXT_DAY]
    assert len(await repository.list_market_factors(NEXT_DAY, VERSION)) == 6


async def test_a_market_far_short_of_its_previous_session_is_incomplete(repository) -> None:
    await _add_rows(repository, _day_rows(["1101.TW", "2330.TW", "2412.TW", "3008.TW"], NEXT_DAY))
    await _add_rows(repository, _day_rows(["6488.TWO"], NEXT_DAY))  # 1 of 2 = 50% < 60%
    assert await _snapshots(repository).compute(NEXT_DAY) == 0
    await _add_rows(repository, _day_rows(["8299.TWO"], NEXT_DAY))
    assert await _snapshots(repository).compute(NEXT_DAY) == 6


async def test_stored_half_market_snapshot_is_deleted_on_refresh(repository) -> None:
    service = _snapshots(repository)
    await service.compute(LAST)
    await _add_rows(repository, _day_rows(["1101.TW", "2330.TW"], NEXT_DAY))
    legacy = [r for r in await repository.list_market_factors(LAST, VERSION) if r.market == "TW"]
    await repository.replace_market_factors(
        NEXT_DAY, VERSION, [r.model_copy(update={"trading_date": NEXT_DAY}) for r in legacy]
    )
    assert await repository.latest_market_factor_date(VERSION) == NEXT_DAY
    assert await service.refresh(recompute_latest=False) == []
    assert await repository.latest_market_factor_date(VERSION) == LAST


async def test_snapshot_missing_a_market_is_rebuilt_when_the_source_has_it(repository) -> None:
    await _snapshots(repository).compute(LAST)
    legacy = [r for r in await repository.list_market_factors(LAST, VERSION) if r.market == "TW"]
    await repository.replace_market_factors(LAST, VERSION, legacy)  # TWO rows are lost
    restarted = _snapshots(repository, backfill_sessions=3)  # a fresh worker process
    assert await restarted.refresh(recompute_latest=False) == [LAST]
    assert {r.market for r in await repository.list_market_factors(LAST, VERSION)} == {"TW", "TWO"}
    assert await restarted.refresh(recompute_latest=False) == []  # settled, no loop


async def test_snapshot_older_than_its_source_rows_is_recomputed_once(repository) -> None:
    early = datetime(2026, 11, 27, 9, tzinfo=UTC)  # rows are stamped 10:00 that day
    service = _snapshots(repository, backfill_sessions=3, clock=lambda: early)
    await service.compute(LAST)
    fresh = _snapshots(repository, backfill_sessions=3, settled={})
    assert await fresh.refresh(recompute_latest=False) == [LAST]
    assert await fresh.refresh(recompute_latest=False) == []
    # the snapshot is now newer than the rows: a new worker process leaves it alone
    assert await _snapshots(repository, backfill_sessions=3).refresh(recompute_latest=False) == []


async def test_a_date_that_computes_no_rows_is_skipped_and_not_retried() -> None:
    repo = MemoryQuantRepository()
    young = [*_stock("1101.TW", days=DAYS[-10:]), *_stock("6488.TWO", days=DAYS[-10:])]
    await repo.upsert_market_stock_days(young)
    settled: dict = {}
    service = _snapshots(repo, settled=settled)
    await _snapshots(repo).compute(LAST)
    assert repo._factors() == {}
    assert await repo.latest_market_factor_date(VERSION) is None
    assert await repo.replace_market_factors(LAST, VERSION, []) == 0
    assert repo._factors() == {}

    calls: list[date] = []
    original = ScreenerSnapshotService.compute

    async def counting(self, trading_date):
        calls.append(trading_date)
        return await original(self, trading_date)

    ScreenerSnapshotService.compute = counting  # type: ignore[method-assign]
    try:
        assert await service.refresh(recompute_latest=False) == []
        assert await service.refresh(recompute_latest=False) == []
        assert len(calls) == 5  # one pass over the backfill dates, none on the second refresh
        await repo.upsert_market_stock_days(_stock("8888.TWO", days=DAYS[-10:]))
        await service.refresh(recompute_latest=False)
        assert LAST in calls[5:]  # source changed -> looked at again
    finally:
        ScreenerSnapshotService.compute = original  # type: ignore[method-assign]


async def test_flow_through_reported_is_the_oldest_market_report(repository) -> None:
    rows = [
        r.model_copy(update={"foreign_net": None, "trust_net": None, "total_net": None})
        for r in list(repository.market_stock_days.values())
        if r.market == "TW" and r.trading_date == LAST
    ]
    await repository.upsert_market_stock_days(rows)
    await _snapshots(repository).compute(LAST)
    reader = ScreenerService(repository)
    assert (await reader.screen()).flow_through == DAYS[-2]  # TW lags, TWO is current
    assert (await reader.screen(market="TWO")).flow_through == LAST
    assert (await reader.stock("0000.TW")).flow_through == DAYS[-2]


async def test_meta_carries_short_labels_and_the_new_wording(repository) -> None:
    await _computed(repository)
    meta = await ScreenerService(repository).meta()
    for item in [*meta["metrics"], *meta["factors"]]:
        assert 0 < len(item["short"]) <= 8, item["key"]
    metrics = {m["key"]: m for m in meta["metrics"]}
    assert metrics["inst_buy_days_60d"]["short"] == "60日買超天數比"
    assert metrics["traded_days_20d"]["label"] == "近 20 日有成交天數"
    presets = {p["key"]: p for p in meta["presets"]}
    assert presets["quiet_accumulation"]["label"] == "資金緩步流入"
    factors = {f["key"]: f for f in meta["factors"]}
    assert factors["accumulation"]["label"] == "緩步流入"
    assert "吸籌" not in presets["quiet_accumulation"]["description"]


async def test_mcp_screen_market_rejects_bad_filters_without_raising() -> None:
    from quant_signal.adapters.mcp.server import screen_market

    bad = (
        [{"min": 1}],
        [{"key": "ret_20d", "min": "abc"}],
        [{"key": "ret_20d", "min": float("nan")}],
        [{"key": "ret_20d", "max": float("inf")}],
        [{"key": "trend_aligned", "equals": False}],
        [{"key": "ret_20d"}],
        ["ret_20d"],
    )
    for filters in bad:
        result = await screen_market(filters=filters)
        assert "error" in result and isinstance(result["error"], str), filters
    assert "equals" in (await screen_market(filters=[{"key": "x", "equals": False}]))["error"]
    assert "error" in await screen_market(as_of="not-a-date")


# ------------------------------------------------- staleness: feeds other than prices


def _valuation(day: date, stamp: datetime, pe: float = 12.0) -> ValuationDay:
    return ValuationDay(
        symbol="2330.TW",
        trading_date=day,
        source="twse",
        pe_ratio=pe,
        available_at=stamp,
    )


def _pe(repository: MemoryQuantRepository, day: date) -> float | None:
    rows = repository.market_factors[(VERSION, day)]
    return next(r for r in rows if r.symbol == "2330.TW").metrics.get("pe_ratio")


async def test_snapshot_is_rebuilt_when_a_feed_it_reads_changes(repository) -> None:
    taipei = ZoneInfo("Asia/Taipei")
    previous = DAYS[-2]
    await repository.upsert_valuation_daily(
        [_valuation(previous, datetime.combine(previous, time(18), taipei), pe=10.0)]
    )
    await _snapshots(repository, backfill_sessions=3).refresh()
    assert _pe(repository, LAST) == 10.0  # the 27th has no valuation row yet: the 26th is used

    def fresh_service() -> ScreenerSnapshotService:  # a new process: nothing remembered
        return _snapshots(repository, backfill_sessions=3)

    assert await fresh_service().refresh(recompute_latest=False) == []  # nothing changed

    # a row for the 27th is fetched late (Saturday) and stamped with the fetch time: it is not
    # visible as of the 27th, so the snapshot stays as it is
    saturday = datetime(2026, 11, 28, 10, 55, tzinfo=taipei)
    await repository.upsert_valuation_daily([_valuation(LAST, saturday, pe=20.0)])
    assert await fresh_service().refresh(recompute_latest=False) == []
    assert _pe(repository, LAST) == 10.0

    # the repair (migration 0022) lowers the stamp to the publication time: the next refresh
    # notices - although nothing was "written after the snapshot" - and rebuilds that date
    repository.valuation_rows[("2330.TW", LAST, "twse")] = _valuation(
        LAST, datetime.combine(LAST, time(18), taipei), pe=20.0
    )
    assert await fresh_service().refresh(recompute_latest=False) == [LAST]
    assert _pe(repository, LAST) == 20.0
    assert await fresh_service().refresh(recompute_latest=False) == []  # and only once

    # a new row in another feed (short lending) visible as of that date also counts
    sbl = ShortLendingDay(
        symbol="2330.TW",
        trading_date=LAST,
        source="twse_twt93u",
        sbl_balance=1000,
        available_at=datetime.combine(LAST, time(22, 40), taipei),
    )
    await repository.upsert_short_lending([sbl])
    assert await fresh_service().refresh(recompute_latest=False) == [LAST]


async def test_every_preset_declares_the_metrics_it_depends_on(repository) -> None:
    meta = await ScreenerService(repository).meta()
    keys = {m["key"] for m in meta["metrics"]}
    by_key = {p["key"]: p for p in meta["presets"]}
    for preset in by_key.values():
        assert preset["requires"] and set(preset["requires"]) <= keys
        assert all(item["key"] in preset["requires"] for item in preset["filters"])
    assert by_key["value_yield"]["requires"][:2] == ["pe_percentile_250d", "dividend_yield_pct"]
    assert "futures_oi_change_5d_pct" in by_key["futures_oi_up"]["requires"]
    assert "composite" not in by_key["balanced"]["requires"]  # scores are always computed


async def test_unavailable_metrics_comes_from_the_loaded_snapshot_and_ignores_the_market(
    repository,
) -> None:
    await _computed(repository)
    service = ScreenerService(repository)
    everything = await service.screen()
    only_otc = await service.screen(market="TWO")
    assert everything.unavailable_metrics == only_otc.unavailable_metrics
    rows = await repository.list_market_factors(LAST, VERSION)
    present = {k for row in rows for k, v in row.metrics.items() if v is not None}
    expected = [m["key"] for m in (await service.meta())["metrics"] if m["key"] not in present]
    assert everything.unavailable_metrics == expected and expected  # e.g. no valuation yet
    assert (await ScreenerService(MemoryQuantRepository()).screen()).unavailable_metrics == []


async def test_market_days_repaired_after_newer_snapshots_get_theirs(repository) -> None:
    """A day whose OTC rows were missing (a failed fetch) and stored later is published."""
    gaps = [DAYS[-7], DAYS[-6]]
    removed = {
        key: row
        for key, row in repository.market_stock_days.items()
        if row.market == "TWO" and row.trading_date in gaps
    }
    for key in removed:
        del repository.market_stock_days[key]
    service = _snapshots(repository, backfill_sessions=5, settled={})
    for day in DAYS[-9:]:
        await service.compute(day)
    assert {d for (_, d) in repository.market_factors}.isdisjoint(gaps)

    await repository.upsert_market_stock_days(list(removed.values()))  # the repair
    # The newer-than-newest catch-up never looks behind the newest snapshot.
    assert await service.refresh(recompute_latest=False) == []
    # Bounded per call, newest gap first; nothing older than the oldest snapshot.
    assert await service.refresh(recompute_latest=False, fill_gaps=1) == [DAYS[-6]]
    assert await service.refresh(recompute_latest=False, fill_gaps=1) == [DAYS[-7]]
    assert await service.refresh(recompute_latest=False, fill_gaps=1) == []
    assert (VERSION, DAYS[-10]) not in repository.market_factors
    assert await repository.latest_market_factor_date(VERSION) == LAST


async def test_gap_fill_skips_days_still_incomplete_or_computed_empty(repository) -> None:
    gap = DAYS[-6]
    for key, row in list(repository.market_stock_days.items()):
        if row.market == "TWO" and row.trading_date == gap:
            del repository.market_stock_days[key]
    service = _snapshots(repository, backfill_sessions=5, settled={})
    for day in DAYS[-9:]:
        await service.compute(day)

    calls: list[date] = []
    original = ScreenerSnapshotService.compute

    async def counting(self, trading_date):
        calls.append(trading_date)
        return await original(self, trading_date)

    ScreenerSnapshotService.compute = counting  # type: ignore[method-assign]
    try:
        # TWO is still missing: not publishable, so no compute is spent on it.
        assert await service.refresh(recompute_latest=False, fill_gaps=2) == []
        assert gap not in calls
    finally:
        ScreenerSnapshotService.compute = original  # type: ignore[method-assign]
