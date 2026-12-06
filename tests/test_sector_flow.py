"""Weekly sector money flow: week bucketing, coverage, streaks, lists, shares, REST."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sector_flow_support import (
    DAILY_MARKET_TURNOVER,
    NOW,
    calendar,
    holdings,
    industries,
    monday_of,
    sessions,
    stock_rows,
)

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application.sector_flow import (
    SectorFlowService,
    build_cells,
    build_group,
    chain_pct,
    classify,
    rank_groups,
    streak_of,
    week_infos,
    week_start,
)
from quant_signal.application.sector_flow_ports import GroupWeekRow, MarketWeekRow
from quant_signal.infrastructure.memory import MemoryQuantRepository

HOLIDAY_WEEK = date(2026, 10, 26)  # no Monday: 10-26 is a holiday
FRIDAY_HOLIDAY_WEEK = date(2026, 10, 5)  # no Friday: 10-09 is a holiday
CURRENT_WEEK = date(2026, 11, 30)


def _days(first: date, *offsets: int) -> list[date]:
    return [first + timedelta(days=offset) for offset in offsets]


def _market(week: date, days: list[date], *, two: list[date] | None = None) -> MarketWeekRow:
    return MarketWeekRow(week, 1e9, 0.0, days, days, days if two is None else two)


@pytest.fixture
async def repository() -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(stock_rows())
    await repo.upsert_market_industries(industries())
    await repo.upsert_shareholding_distribution(holdings())
    return repo


def _service(repo: MemoryQuantRepository, now: datetime = NOW, **kwargs) -> SectorFlowService:
    return SectorFlowService(repo, clock=lambda: now, **kwargs)


# ------------------------------------------------------------------ week bucketing
def test_week_start_is_the_iso_monday() -> None:
    assert week_start(date(2026, 11, 6)) == date(2026, 11, 2)  # Friday
    assert week_start(date(2026, 11, 8)) == date(2026, 11, 2)  # Sunday
    assert week_start(date(2026, 11, 9)) == date(2026, 11, 9)  # Monday
    assert monday_of(date(2026, 12, 2)) == CURRENT_WEEK


def test_sessions_come_from_the_calendar_so_holiday_weeks_are_complete() -> None:
    market = [
        _market(HOLIDAY_WEEK, _days(HOLIDAY_WEEK, 1, 2, 3, 4)),  # Monday is a holiday
        _market(FRIDAY_HOLIDAY_WEEK, _days(FRIDAY_HOLIDAY_WEEK, 0, 1, 2, 3)),  # Friday is one
    ]
    infos = week_infos(market, reference=date(2026, 11, 1))
    assert [(i.week_start, i.sessions, i.expected_sessions, i.partial) for i in infos] == [
        (FRIDAY_HOLIDAY_WEEK, 4, 4, False),
        (HOLIDAY_WEEK, 4, 4, False),
    ]
    assert not any(i.short for i in infos)  # four sessions are not a short week


def test_an_as_of_on_the_holiday_friday_shows_the_finished_week_as_complete() -> None:
    week = _market(FRIDAY_HOLIDAY_WEEK, _days(FRIDAY_HOLIDAY_WEEK, 0, 1, 2, 3))
    assert week_infos([week], reference=date(2026, 10, 9))[0].partial is False  # the holiday
    assert week_infos([week], reference=date(2026, 10, 7))[0].partial is True  # Wednesday


def test_a_missing_friday_keeps_the_week_partial_instead_of_a_four_session_week() -> None:
    week = _market(date(2026, 11, 16), _days(date(2026, 11, 16), 0, 1, 2, 3))
    info = week_infos([week], reference=date(2026, 11, 23))[0]
    assert (info.sessions, info.expected_sessions, info.partial) == (4, 5, True)


def test_a_week_is_partial_until_both_exchanges_have_every_session() -> None:
    monday = date(2026, 11, 9)
    full = _days(monday, 0, 1, 2, 3, 4)
    only_tw = _market(monday, full, two=_days(monday, 0, 1, 3, 4))  # no TPEx rows on Wednesday
    assert week_infos([only_tw], reference=date(2026, 11, 16))[0].partial is True
    assert week_infos([_market(monday, full)], reference=date(2026, 11, 16))[0].partial is False


def test_the_running_week_is_partial() -> None:
    week = _market(CURRENT_WEEK, _days(CURRENT_WEEK, 0, 1, 2))
    assert week_infos([week], reference=date(2026, 12, 2))[0].partial is True
    assert week_infos([week], reference=date(2026, 12, 5))[0].partial is True  # Thu / Fri missing


def test_a_week_with_fewer_than_three_sessions_is_short() -> None:
    monday = date(2026, 11, 9)
    week = _market(monday, _days(monday, 0, 1))
    info = week_infos([week], reference=date(2026, 11, 16), is_session=lambda d: d.weekday() < 2)[0]
    assert info.short and info.expected_sessions == 2 and info.partial is False


def test_the_unclassified_share_is_reported_per_week() -> None:
    row = MarketWeekRow(CURRENT_WEEK, 1000.0, 50.0, [date(2026, 12, 1)])
    assert week_infos([row], reference=date(2026, 12, 1))[0].unclassified_share == 0.05


# ------------------------------------------------------------------ persistence math
def test_streaks_count_back_from_the_newest_week_and_skip_unknown_weeks() -> None:
    assert streak_of([1.0, -1.0, 2.0, 3.0]) == 2
    assert streak_of([1.0, 2.0, -3.0, -1.0, -2.0]) == -3
    assert streak_of([1.0, 2.0, 0.0]) == 0
    assert streak_of([1.0, 2.0, None]) == 2  # an unknown newest week does not break it
    assert streak_of([1.0, None, 2.0]) == 2  # nor one in the middle
    assert streak_of([-1.0, None, 2.0, 1.0]) == 2
    assert streak_of([None, None]) == 0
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
    assert classify(**quiet, concentrated=True) is None  # one stock or too few stocks


def _synthetic_group(code: str, nets: list[float | None], *, stocks: int = 5, flow: float = 1.0):
    """A group over complete weeks with the given weekly net values (None: no report)."""
    monday = date(2026, 6, 1)
    weeks = week_infos(
        [
            _market(monday + timedelta(weeks=i), _days(monday + timedelta(weeks=i), 0, 1, 2, 3, 4))
            for i in range(len(nets))
        ],
        reference=date(2027, 1, 1),
    )
    rows = {
        info.week_start: GroupWeekRow(
            info.week_start,
            code,
            "測試",
            stocks,
            1e9,
            1e9 * flow if net is not None else 0.0,
            net,
            net,
            net,
            net,
            1.0,
            1.0,
        )
        for info, net in zip(weeks, nets, strict=True)
    }
    cells = build_cells(weeks, rows, None)
    return build_group(code, "測試", weeks, cells, rows, None, None)


def test_a_week_with_too_little_institutional_coverage_is_unknown() -> None:
    cells = build_cells(
        week_infos(
            [_market(date(2026, 11, 9), _days(date(2026, 11, 9), 0, 1, 2, 3, 4))],
            reference=date(2026, 12, 1),
        ),
        {
            date(2026, 11, 9): GroupWeekRow(
                date(2026, 11, 9), "14", "建材", 3, 3e9, 1e9, -1e8, -1e8, -1e8, -3e8, 0.0, 0.0
            )
        },
        None,
    )
    cell = cells[0]
    assert cell.flow_coverage == pytest.approx(1 / 3)
    assert cell.total_net_value is None and cell.net_share_of_turnover is None
    assert cell.foreign_net_value is None  # nothing partial is shown as if it were the week


def test_seven_buying_weeks_then_five_selling_weeks_is_in_neither_list() -> None:
    reversed_trend = _synthetic_group("07", [5e8] * 7 + [-1e8] * 5)
    assert reversed_trend.score is not None and reversed_trend.score > 0
    assert (reversed_trend.cumulative_net_value or 0) > 0
    assert reversed_trend.streak == -5
    _, inflow, outflow = rank_groups([reversed_trend])
    assert inflow == [] and outflow == []
    _, inflow, outflow = rank_groups(
        [
            _synthetic_group("08", [-1e8] + [5e8] * 10),
            _synthetic_group("09", [1e8] + [-5e8] * 10),
        ]
    )
    assert inflow == ["08"] and outflow == ["09"]
    # the mirror: 7 selling weeks then 5 buying weeks
    _, inflow, outflow = rank_groups([_synthetic_group("10", [-5e8] * 7 + [1e8] * 5)])
    assert inflow == [] and outflow == []


def test_a_thin_or_dominated_group_gets_no_signal_and_no_place_in_the_lists() -> None:
    steady = [5e8] * 11 + [-1e8]
    assert not _synthetic_group("11", steady).concentrated
    assert _synthetic_group("12", steady, stocks=2).concentrated
    assert _synthetic_group("12", steady, stocks=2).signal is None
    _, inflow, _ = rank_groups([_synthetic_group("12", steady, stocks=2)])
    assert inflow == []


def test_share_change_is_none_when_the_group_had_no_rows_the_week_before() -> None:
    monday = date(2026, 11, 2)
    weeks = week_infos(
        [
            _market(monday + timedelta(weeks=i), _days(monday + timedelta(weeks=i), 0, 1, 2, 3, 4))
            for i in range(3)
        ],
        reference=date(2026, 12, 1),
    )

    def row(week: date) -> GroupWeekRow:
        return GroupWeekRow(week, "9", "新", 3, 1e8, 1e8, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0)

    rows = {
        weeks[0].week_start: row(weeks[0].week_start),
        weeks[2].week_start: row(weeks[2].week_start),
    }
    cells = build_cells(weeks, rows, None)  # no rows before the first shown week either
    assert [c.turnover_share_change for c in cells] == [None, None, None]
    after_gap = build_cells(
        weeks,
        {
            weeks[1].week_start: row(weeks[1].week_start),
            weeks[2].week_start: row(weeks[2].week_start),
        },
        0.05,
    )
    assert after_gap[0].turnover_share_change is None  # nothing in its own first week
    assert after_gap[1].turnover_share_change is None  # nothing the week before
    assert after_gap[2].turnover_share_change == pytest.approx(0.0)


# ----------------------------------------------------------------------- the service
async def test_overview_series_match_a_hand_computation(repository) -> None:
    result = await _service(repository).overview(weeks=8)

    # Nine ISO weeks are stored (from 2026-10-05); the newest eight are shown.
    assert [w.week_start for w in result.weeks] == [
        date(2026, 10, 12) + timedelta(weeks=i) for i in range(8)
    ]
    assert [w.sessions for w in result.weeks] == [5, 5, 4, 5, 5, 5, 5, 3]
    assert result.weeks[-1].partial and not any(w.partial for w in result.weeks[:-1])
    holiday = next(w for w in result.weeks if w.week_start == HOLIDAY_WEEK)
    assert holiday.sessions == 4 and holiday.expected_sessions == 4 and not holiday.partial
    assert result.data_through == date(2026, 12, 2)
    assert result.classification_date == date(2026, 10, 1)

    by_code = {g.code: g for g in result.groups}
    semis = by_code["24"]
    days = sessions()
    # Three stocks, each (1.0M + 0.5M + 0.25M) shares a day, valued at each day's close
    week_days = [d for d in days if monday_of(d) == HOLIDAY_WEEK]
    expected = sum(3 * 1_750_000 * 100 * 1.01 ** (days.index(d) + 1) for d in week_days)
    cell = next(c for c in semis.cells if c.week_start == HOLIDAY_WEEK)
    assert cell.total_net_value == pytest.approx(expected)
    assert cell.foreign_net_value == pytest.approx(
        sum(3 * 1_000_000 * 100 * 1.01 ** (days.index(d) + 1) for d in week_days)
    )
    turnover = 4e9 * 4
    assert cell.turnover_value == pytest.approx(turnover)
    assert cell.flow_coverage == pytest.approx(1.0)
    assert cell.net_share_of_turnover == pytest.approx(expected / turnover)
    assert cell.stock_count == 3
    # Stocks rising 1% a day: a four-session week returns 1.01**4 - 1 for all of them.
    assert cell.return_equal_pct == pytest.approx((1.01**4 - 1) * 100)
    assert cell.return_weighted_pct == pytest.approx((1.01**4 - 1) * 100)


async def test_shares_of_every_week_sum_to_one_hundred_percent(repository) -> None:
    result = await _service(repository).overview(weeks=8)

    for index, week in enumerate(result.weeks):
        total = sum(g.cells[index].turnover_share for g in result.groups)
        assert total + week.unclassified_share == pytest.approx(1.0)
    assert result.weeks[0].unclassified_share == pytest.approx(1e8 / DAILY_MARKET_TURNOVER)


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
    assert semis.signal is None and build.signal is None  # ran up too far / price did not run
    assert not semis.concentrated and semis.top_stock_share == pytest.approx(1 / 3)
    assert result.inflow_codes == ["24"]
    # Cement sold in only 4 of 7 weeks (57%): below the 60% a list needs.
    assert result.outflow_codes == ["14"]
    assert [g.code for g in result.groups][:3] == ["24", "01", "14"]
    assert [g.rank for g in result.groups][:3] == [1, 2, 3]


async def test_one_exchanges_missing_institutional_report_makes_the_week_unknown(
    repository,
) -> None:
    week = date(2026, 11, 9)
    rows = [
        r.model_copy(
            update={"foreign_net": None, "trust_net": None, "dealer_net": None, "total_net": None}
        )
        for r in stock_rows()
        if r.market == "TWO" and monday_of(r.trading_date) == week
    ]
    await repository.upsert_market_stock_days(rows)
    result = await _service(repository).overview(weeks=8)
    build = next(g for g in result.groups if g.code == "14")  # 1 of its 3 stocks is on TPEx
    cell = next(c for c in build.cells if c.week_start == week)

    assert cell.flow_coverage == pytest.approx(2 / 3)
    assert cell.total_net_value is None and cell.net_share_of_turnover is None
    # six known weeks, all selling; the unknown week neither counts nor breaks the streak
    assert (build.known_weeks, build.sell_weeks, build.streak) == (6, 6, -7 + 1)
    semis = next(g for g in result.groups if g.code == "24")
    assert semis.known_weeks == 7  # an all-TW group is unaffected


async def test_a_short_week_is_neither_a_buy_nor_a_sell_nor_a_break() -> None:
    repo = MemoryQuantRepository()
    short = date(2026, 11, 9)
    kept = [
        r
        for r in stock_rows()
        if not (monday_of(r.trading_date) == short and r.trading_date.weekday() >= 2)
    ]
    await repo.upsert_market_stock_days(kept)
    await repo.upsert_market_industries(industries())
    base = calendar()
    service = _service(
        repo, is_session=lambda d: base(d) and not (monday_of(d) == short and d.weekday() >= 2)
    )
    result = await service.overview(weeks=8)
    week = next(w for w in result.weeks if w.week_start == short)
    semis = next(g for g in result.groups if g.code == "24")

    assert week.short and week.expected_sessions == 2 and not week.partial
    assert (semis.known_weeks, semis.buy_weeks) == (6, 6)  # the short week is not counted
    assert semis.streak == 6  # and does not break the streak


async def test_a_dominated_group_has_no_signal_and_is_kept_out_of_the_lists(repository) -> None:
    boosted = [
        r.model_copy(update={"foreign_net": r.foreign_net * 10, "total_net": r.total_net * 10})
        for r in stock_rows()
        if r.symbol == "2330.TW"
    ]
    await repository.upsert_market_stock_days(boosted)
    result = await _service(repository).overview(weeks=8)
    semis = next(g for g in result.groups if g.code == "24")

    assert semis.top_stock_symbol == "2330.TW" and semis.top_stock_name == "N2330"
    assert semis.top_stock_share == pytest.approx(10 / 12)
    assert semis.concentrated and semis.signal is None
    assert "24" not in result.inflow_codes
    assert semis.rank == 1  # it still ranks and shows in the grid


async def test_a_group_with_two_stocks_is_kept_out_of_the_lists() -> None:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(stock_rows())
    moved = [i for i in industries() if i.symbol != "2303.TW"]
    await repo.upsert_market_industries(moved)  # 2303.TW loses its industry
    result = await _service(repo).overview(weeks=8)
    semis = next(g for g in result.groups if g.code == "24")

    assert semis.stock_count == 2 and semis.concentrated
    assert result.inflow_codes == []


async def test_large_holder_change_is_weighted_and_names_a_dominating_stock(repository) -> None:
    result = await _service(repository).overview(weeks=8)
    by_code = {g.code: g for g in result.groups}

    assert result.holders.weeks_available == 2 and result.holders.ready
    assert result.holders.first_date == date(2026, 11, 20)
    assert result.holders.last_date == date(2026, 11, 27)
    # Equal shares outstanding and equal prices: the mean of the stocks' changes.
    assert by_code["24"].large_holder_change_pts == pytest.approx(1.0)
    assert by_code["14"].large_holder_change_pts == pytest.approx(-2.0)
    assert by_code["24"].large_holder_stocks == 3
    assert by_code["24"].large_holder_top_share == pytest.approx(1 / 3)
    assert by_code["01"].large_holder_change_pts is None  # no shareholding rows

    skewed = [
        h.model_copy(update={"pct_ge400": h.pct_ge400 + 20})
        if h.symbol == "2330.TW" and h.data_date == date(2026, 11, 27)
        else h
        for h in holdings()
    ]
    await repository.upsert_shareholding_distribution([])  # keep the store as is
    repository.shareholding_rows.clear()
    await repository.upsert_shareholding_distribution(skewed)
    sector = next(
        g
        for g in (await _service(repository, now=NOW + timedelta(days=1)).overview(weeks=8)).groups
        if g.code == "24"
    )
    assert sector.large_holder_top_symbol == "2330.TW"
    assert sector.large_holder_top_name == "N2330"
    assert sector.large_holder_top_share == pytest.approx(21 / 23)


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
    # The unpublished Friday is not counted and the week is flagged, not passed as 4 sessions.
    assert past.weeks[-1].sessions == 4 and past.weeks[-1].partial
    thursday = await _service(repo).overview(weeks=5, as_of=date(2026, 11, 19))
    assert thursday.weeks[-1].partial  # the week had not ended on the as-of date
    later = await _service(repo).overview(weeks=5, as_of=date(2026, 11, 23))
    assert later.data_through == date(2026, 11, 23)  # Friday's rows are published by now
    assert later.weeks[-2].sessions == 5 and not later.weeks[-2].partial


async def test_as_of_on_a_holiday_friday_shows_that_week_complete(repository) -> None:
    result = await _service(repository).overview(weeks=5, as_of=date(2026, 10, 9))
    week = result.weeks[-1]
    assert week.week_start == FRIDAY_HOLIDAY_WEEK and week.expected_sessions == 4
    assert not week.partial


async def test_detail_lists_top_stocks_by_cumulative_net_buying(repository) -> None:
    detail = await _service(repository).detail("24", weeks=8)

    assert detail.group is not None and detail.group.code == "24"
    assert detail.classification_date == date(2026, 10, 1)
    assert [s.symbol for s in detail.top_buyers] == ["2303.TW", "2330.TW", "2454.TW"]
    assert detail.top_buyers[0].net_value == pytest.approx(detail.top_buyers[1].net_value)
    assert detail.top_sellers == []
    selling = await _service(repository).detail("14", weeks=8)
    assert {s.symbol for s in selling.top_sellers} == {"2501.TW", "2504.TWO", "2542.TW"}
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
    assert body["rules"]["min_coverage"] == 0.95 and body["classification_date"] == "2026-10-01"
    assert body["holders"]["ready"] is True
    assert detail.status_code == 200 and detail.json()["top_buyers"][0]["symbol"] == "2303.TW"
    assert missing.status_code == 404 and missing.json()["detail"] == "找不到這個類股"
    assert too_few.status_code == 422 and too_many.status_code == 422
