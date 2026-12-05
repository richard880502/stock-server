"""Weekly sector money flow: week bucketing, streaks, shares, ranking, REST."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sector_flow_support import (
    NOW,
    holdings,
    industries,
    monday_of,
    sessions,
    stock_rows,
)

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application.sector_flow import (
    SectorFlowService,
    chain_pct,
    classify,
    rank_groups,
    streak_of,
    week_infos,
    week_start,
)
from quant_signal.application.sector_flow_ports import MarketWeekRow
from quant_signal.infrastructure.memory import MemoryQuantRepository

HOLIDAY_WEEK = date(2026, 11, 2)
CURRENT_WEEK = date(2026, 11, 30)


def _market(week: date, days: list[date]) -> MarketWeekRow:
    return MarketWeekRow(week, 1e9, 0.0, days)


@pytest.fixture
async def repository() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(stock_rows())
    await repo.upsert_market_industries(industries())
    await repo.upsert_shareholding_distribution(holdings())
    return repo


def _service(repo: MemoryQuantRepository, now: datetime = NOW) -> SectorFlowService:
    return SectorFlowService(repo, clock=lambda: now)


# ------------------------------------------------------------------ week bucketing
def test_week_start_is_the_iso_monday() -> None:
    assert week_start(date(2026, 11, 6)) == date(2026, 11, 2)  # Friday
    assert week_start(date(2026, 11, 8)) == date(2026, 11, 2)  # Sunday
    assert week_start(date(2026, 11, 9)) == date(2026, 11, 9)  # Monday
    assert monday_of(date(2026, 12, 2)) == CURRENT_WEEK


def test_a_holiday_week_is_complete_and_the_running_week_is_partial() -> None:
    market = [
        _market(date(2026, 10, 26), [date(2026, 10, 26 + i) for i in range(5)]),
        _market(HOLIDAY_WEEK, [date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 6)]),
        _market(CURRENT_WEEK, [date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)]),
    ]
    infos = week_infos(market, reference=date(2026, 12, 2))
    assert [(i.week_start, i.sessions, i.partial) for i in infos] == [
        (date(2026, 10, 26), 5, False),
        (HOLIDAY_WEEK, 3, False),  # Friday was a session: nothing is missing
        (CURRENT_WEEK, 3, True),
    ]


def test_a_week_that_ended_early_is_complete_once_the_reference_moves_on() -> None:
    # Friday 2026-11-06 is a holiday here: the last session is Thursday.
    week = _market(HOLIDAY_WEEK, [date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 5)])
    assert week_infos([week], reference=date(2026, 11, 5))[0].partial is True
    assert week_infos([week], reference=date(2026, 11, 7))[0].partial is False
    assert week_infos([week], reference=date(2026, 11, 9))[0].partial is False


def test_the_unclassified_share_is_reported_per_week() -> None:
    row = MarketWeekRow(CURRENT_WEEK, 1000.0, 50.0, [date(2026, 12, 1)])
    assert week_infos([row], reference=date(2026, 12, 1))[0].unclassified_share == 0.05


# ------------------------------------------------------------------ persistence math
def test_streaks_count_back_from_the_newest_week() -> None:
    assert streak_of([1.0, -1.0, 2.0, 3.0]) == 2
    assert streak_of([1.0, 2.0, -3.0, -1.0, -2.0]) == -3
    assert streak_of([1.0, 2.0, 0.0]) == 0
    assert streak_of([1.0, None]) == 0
    assert streak_of([]) == 0


def test_weekly_returns_compound() -> None:
    assert chain_pct([10.0, 10.0]) == pytest.approx(21.0)
    assert chain_pct([10.0, None, -10.0]) == pytest.approx(-1.0)
    assert chain_pct([None]) is None


def test_signal_rules() -> None:
    quiet = {"known": 10, "buy": 7, "sell": 3, "share_change": 0.002, "run_up": 4.0}
    assert classify(**quiet) == "accumulating"
    assert classify(**{**quiet, "run_up": 12.0}) is None  # price already ran
    assert classify(**{**quiet, "share_change": -0.001}) is None  # not drawing turnover
    assert classify(**{**quiet, "buy": 5, "sell": 5}) is None
    assert classify(**{**quiet, "buy": 3, "sell": 7, "run_up": 15.0}) == "distributing"
    assert classify(**{**quiet, "buy": 3, "sell": 7, "run_up": 2.0}) is None  # not high yet
    assert classify(**{**quiet, "known": 3, "buy": 3, "sell": 0}) is None  # too little history


# ----------------------------------------------------------------------- the service
async def test_overview_series_match_a_hand_computation(repository) -> None:
    result = await _service(repository).overview(weeks=8)

    # Nine ISO weeks are stored (from 2026-10-05); the newest eight are shown.
    assert [w.week_start for w in result.weeks] == [
        date(2026, 10, 12) + timedelta(weeks=i) for i in range(8)
    ]
    assert [w.sessions for w in result.weeks] == [5, 5, 5, 3, 5, 5, 5, 3]
    assert result.weeks[-1].partial and not any(w.partial for w in result.weeks[:-1])
    holiday = next(w for w in result.weeks if w.week_start == HOLIDAY_WEEK)
    assert holiday.sessions == 3 and not holiday.partial
    assert result.data_through == date(2026, 12, 2)

    by_code = {g.code: g for g in result.groups}
    semis = by_code["24"]
    days = sessions()
    # (2330: 2.0M + 1.0M + 0.5M shares, 2454: 1.0M + 0.5M + 0.25M) valued at each day's close
    week_days = [d for d in days if monday_of(d) == HOLIDAY_WEEK]
    expected = sum((3_500_000 + 1_750_000) * 100 * 1.01 ** (days.index(d) + 1) for d in week_days)
    cell = next(c for c in semis.cells if c.week_start == HOLIDAY_WEEK)
    assert cell.total_net_value == pytest.approx(expected)
    assert cell.foreign_net_value == pytest.approx(
        sum(3_000_000 * 100 * 1.01 ** (days.index(d) + 1) for d in week_days)
    )
    turnover = 4e9 * 3
    assert cell.turnover_value == pytest.approx(turnover)
    assert cell.net_share_of_turnover == pytest.approx(expected / turnover)
    assert cell.stock_count == 2
    # Two stocks rising 1% a day: a three-session week returns 1.01**3 - 1 for both.
    assert cell.return_equal_pct == pytest.approx((1.01**3 - 1) * 100)
    assert cell.return_weighted_pct == pytest.approx((1.01**3 - 1) * 100)


async def test_shares_of_every_week_sum_to_one_hundred_percent(repository) -> None:
    result = await _service(repository).overview(weeks=8)

    for index, week in enumerate(result.weeks):
        total = sum(g.cells[index].turnover_share for g in result.groups)
        assert total + week.unclassified_share == pytest.approx(1.0)
    # 1e8 of the market's 6.6e9 a day is the unclassified name.
    assert result.weeks[0].unclassified_share == pytest.approx(1e8 / 6.6e9)


async def test_share_change_is_against_the_previous_week(repository) -> None:
    result = await _service(repository).overview(weeks=6)
    semis = next(g for g in result.groups if g.code == "24")

    shares = [c.turnover_share for c in semis.cells]
    # The first shown week still gets a change, from the week that is fetched but not shown.
    assert semis.cells[0].turnover_share_change == pytest.approx(0.0, abs=1e-12)
    assert semis.cells[3].turnover_share_change == pytest.approx(shares[3] - shares[2])
    assert semis.share_change == pytest.approx(shares[-2] - shares[0])  # last *complete* week


async def test_counts_streaks_and_lists_use_complete_weeks_only(repository) -> None:
    result = await _service(repository).overview(weeks=8)
    by_code = {g.code: g for g in result.groups}

    semis, build, cement = by_code["24"], by_code["14"], by_code["01"]
    assert (semis.known_weeks, semis.buy_weeks, semis.sell_weeks) == (7, 7, 0)
    assert semis.streak == 7 and semis.score == 1.0
    assert (build.buy_weeks, build.sell_weeks, build.streak) == (0, 7, -7)
    # Cement bought until the week of 2026-10-26, then sold: of the seven complete weeks
    # shown, three buying and four selling, and the streak is the four selling ones.
    assert (cement.buy_weeks, cement.sell_weeks, cement.streak) == (3, 4, -4)
    assert semis.cumulative_net_value is not None and semis.cumulative_net_value > 0
    assert build.cumulative_net_share is not None and build.cumulative_net_share < 0
    assert semis.run_up_pct == pytest.approx(
        chain_pct([c.return_equal_pct for c in semis.cells[:-1]])
    )
    # Semis ran up far more than 10% while institutions kept buying: not "quiet".
    assert semis.signal is None
    # Construction sold every week but its price did not run up: no distribution flag.
    assert build.signal is None
    assert result.inflow_codes == ["24"]
    assert result.outflow_codes == ["14", "01"]
    assert [g.code for g in result.groups][:3] == ["24", "01", "14"]
    assert [g.rank for g in result.groups][:3] == [1, 2, 3]


async def test_large_holder_change_is_weighted_and_the_coverage_is_reported(repository) -> None:
    result = await _service(repository).overview(weeks=8)
    by_code = {g.code: g for g in result.groups}

    assert result.holders.weeks_available == 2 and result.holders.ready
    assert result.holders.first_date == date(2026, 11, 20)
    assert result.holders.last_date == date(2026, 11, 27)
    # Equal shares outstanding; 2330 closes higher than 2454? Both rise 1% a day from 100,
    # so equal weights: the mean of +1 and +1 points.
    assert by_code["24"].large_holder_change_pts == pytest.approx(1.0)
    assert by_code["14"].large_holder_change_pts == pytest.approx(-2.0)
    assert by_code["24"].large_holder_stocks == 2
    assert by_code["01"].large_holder_change_pts is None  # no shareholding rows


async def test_one_week_of_shareholding_is_not_enough() -> None:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(stock_rows())
    await repo.upsert_market_industries(industries())
    await repo.upsert_shareholding_distribution(
        [row for row in holdings() if row.data_date == date(2026, 11, 27)]
    )
    result = await _service(repo).overview(weeks=8)

    assert result.holders.weeks_available == 1 and not result.holders.ready
    assert all(g.large_holder_change_pts is None for g in result.groups)


async def test_as_of_ignores_data_published_later() -> None:
    repo = MemoryQuantRepository()
    # Friday 2026-11-20's rows are only published on the 23rd.
    late = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
    await repo.upsert_market_stock_days(stock_rows(published_after={date(2026, 11, 20): late}))
    await repo.upsert_market_industries(industries())

    past = await _service(repo).overview(weeks=5, as_of=date(2026, 11, 21))

    assert past.data_through == date(2026, 11, 19)
    assert past.weeks[-1].week_start == date(2026, 11, 16)
    assert past.weeks[-1].sessions == 4  # the unpublished Friday is not counted
    thursday = await _service(repo).overview(weeks=5, as_of=date(2026, 11, 19))
    assert thursday.weeks[-1].partial  # the week had not ended on the as-of date
    later = await _service(repo).overview(weeks=5, as_of=date(2026, 11, 23))
    assert later.data_through == date(2026, 11, 23)  # Friday's rows are published by now
    assert later.weeks[-2].sessions == 5


async def test_detail_lists_top_stocks_by_cumulative_net_buying(repository) -> None:
    detail = await _service(repository).detail("24", weeks=8)

    assert detail.group is not None and detail.group.code == "24"
    assert [s.symbol for s in detail.top_buyers] == ["2330.TW", "2454.TW"]
    assert detail.top_buyers[0].net_value == pytest.approx(2 * detail.top_buyers[1].net_value)
    assert detail.top_sellers == []
    selling = await _service(repository).detail("14", weeks=8)
    assert {s.symbol for s in selling.top_sellers} == {"2501.TW", "2504.TWO"}
    assert (await _service(repository).detail("77", weeks=8)).group is None


async def test_empty_store_gives_an_empty_answer() -> None:
    result = await _service(MemoryQuantRepository()).overview(weeks=8)
    assert result.weeks == [] and result.groups == [] and not result.classification_ready


async def test_rank_groups_orders_by_score_then_net_share(repository) -> None:
    result = await _service(repository).overview(weeks=8)
    shuffled = list(reversed(result.groups))
    ordered, inflow, outflow = rank_groups([g.model_copy(update={"rank": None}) for g in shuffled])
    assert [g.code for g in ordered] == [g.code for g in result.groups]
    assert (inflow, outflow) == (result.inflow_codes, result.outflow_codes)


async def test_overview_is_cached_until_the_data_changes(repository) -> None:
    service = _service(repository)
    first = await service.overview(weeks=8)
    second = await service.overview(weeks=8)
    assert first.groups == second.groups
    await repository.upsert_market_stock_days(
        [r.model_copy(update={"turnover_value": 9e9}) for r in stock_rows()[:1]]
    )
    third = await service.overview(weeks=8)
    assert third.groups[0].cells != first.groups[0].cells or third.groups != first.groups


# --------------------------------------------------------------------------- REST
async def test_rest_endpoints(repository) -> None:
    async def override():
        yield repository

    app.dependency_overrides[get_repository] = override
    try:
        with TestClient(app) as client:
            params = {"weeks": 8, "as_of": "2026-12-02"}
            overview = client.get("/api/v1/market/sector-flows", params=params)
            detail = client.get("/api/v1/market/sector-flows/24", params=params)
            missing = client.get("/api/v1/market/sector-flows/77", params=params)
            too_few = client.get("/api/v1/market/sector-flows", params={"weeks": 3})
            too_many = client.get("/api/v1/market/sector-flows", params={"weeks": 27})
    finally:
        app.dependency_overrides.clear()

    assert overview.status_code == 200
    body = overview.json()
    assert len(body["weeks"]) == 8 and body["weeks"][-1]["partial"] is True
    assert body["inflow_codes"] and body["rules"]["min_weeks"] == 4
    assert body["holders"]["ready"] is True
    assert detail.status_code == 200 and detail.json()["top_buyers"][0]["symbol"] == "2330.TW"
    assert missing.status_code == 404
    assert too_few.status_code == 422 and too_many.status_code == 422
