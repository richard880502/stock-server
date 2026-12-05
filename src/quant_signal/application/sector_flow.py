"""Week-by-week money flow per industry group (跨週族群資金流向).

The aggregation happens in the store (SQL, grouped by ISO week and industry); this module
turns those rows into the grid, the persistence measures and the ranking, all with fixed
rules so the same data always gives the same answer. Everything is point-in-time: rows
published after the as-of cut-off are ignored, like the sector rotation view.

Persistence rules (stated to the user as well, see ``SectorFlowRules``):

* Only complete weeks count; the week still running is shown but left out of every count.
* A week is a *buying* week when the group's net institutional value is positive, a
  *selling* week when negative. Score = (buying weeks - selling weeks) / known weeks, and a
  group is ranked only once it has ``MIN_WEEKS`` known weeks.
* "Quietly accumulating": buying in at least 60% of the known weeks, a turnover share that
  rose from the first to the last complete week, and a price run-up over the window below 10%.
* "Distribution": selling in at least 60% of the known weeks while the price run-up is 10% or more.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.result_cache import ResultCache
from quant_signal.application.sector_flow_ports import (
    GroupWeekRow,
    HolderChanges,
    MarketWeekRow,
    SectorFlowRepository,
    StockFlowRow,
)
from quant_signal.domain.models import SyncJobKind
from quant_signal.domain.sector_flow import (
    FlowSignal,
    SectorFlowCell,
    SectorFlowDetail,
    SectorFlowGroup,
    SectorFlowHolderCoverage,
    SectorFlowOverview,
    SectorFlowRules,
    SectorFlowStock,
    SectorFlowWeekInfo,
)

MIN_WEEKS = 4
DEFAULT_WEEKS = 12
MAX_WEEKS = 26
STREAK_RATIO = 0.6
RUN_UP_LIMIT_PCT = 10.0
LIST_SIZE = 5
HOLDER_WEEKS_NEEDED = 2
DETAIL_STOCKS = 10

RULES = SectorFlowRules(
    min_weeks=MIN_WEEKS,
    streak_ratio=STREAK_RATIO,
    run_up_limit_pct=RUN_UP_LIMIT_PCT,
    list_size=LIST_SIZE,
)

_overview_cache = ResultCache(max_entries=32)
_detail_cache = ResultCache(max_entries=64)


# ---------------------------------------------------------------- pure calculations
def week_start(day: date) -> date:
    """The Monday of the ISO week that holds ``day``."""
    return day - timedelta(days=day.weekday())


def week_infos(market: list[MarketWeekRow], *, reference: date) -> list[SectorFlowWeekInfo]:
    """One column per week with sessions, oldest first.

    A week is *partial* while ``reference`` (today, or the as-of date) has not passed its
    Friday and its last session is earlier than that Friday. A holiday week that really
    ended early is complete as soon as the reference date moves into a later week.
    """
    infos: list[SectorFlowWeekInfo] = []
    for row in sorted(market, key=lambda item: item.week_start):
        if not row.sessions:
            continue
        friday = row.week_start + timedelta(days=4)
        last = max(row.sessions)
        infos.append(
            SectorFlowWeekInfo(
                week_start=row.week_start,
                last_session=last,
                sessions=len(row.sessions),
                partial=last < friday and reference <= friday,
                market_turnover_value=row.turnover_value,
                unclassified_share=(
                    row.unclassified_turnover / row.turnover_value if row.turnover_value > 0 else 0
                ),
            )
        )
    return infos


def streak_of(values: list[float | None]) -> int:
    """Consecutive weeks ending at the newest one: + for buying, - for selling, 0 if none.

    A missing or exactly zero week ends the streak.
    """
    run = 0
    for value in reversed(values):
        if value is None or value == 0:
            break
        direction = 1 if value > 0 else -1
        if run != 0 and (run > 0) != (direction > 0):
            break
        run += direction
    return run


def chain_pct(returns_pct: list[float | None]) -> float | None:
    """Compound weekly returns (in percent) into one return; None when no week has one."""
    known = [value for value in returns_pct if value is not None]
    if not known:
        return None
    level = 1.0
    for value in known:
        level *= 1 + value / 100
    return (level - 1) * 100


def classify(
    *, known: int, buy: int, sell: int, share_change: float | None, run_up: float | None
) -> FlowSignal | None:
    if known < MIN_WEEKS or run_up is None:
        return None
    if buy / known >= STREAK_RATIO and share_change is not None and share_change > 0:
        return "accumulating" if run_up < RUN_UP_LIMIT_PCT else None
    if sell / known >= STREAK_RATIO and run_up >= RUN_UP_LIMIT_PCT:
        return "distributing"
    return None


def build_cells(
    weeks: list[SectorFlowWeekInfo],
    rows: dict[date, GroupWeekRow],
    previous_share: float | None,
) -> list[SectorFlowCell]:
    """A group's cell per shown week; ``previous_share`` is its share the week before."""
    cells: list[SectorFlowCell] = []
    last_share = previous_share
    for info in weeks:
        row = rows.get(info.week_start)
        share = (
            row.turnover_value / info.market_turnover_value
            if row is not None and info.market_turnover_value > 0
            else 0.0
        )
        net_share = (
            row.total_net_value / row.flow_turnover
            if row is not None and row.total_net_value is not None and row.flow_turnover > 0
            else None
        )
        cells.append(
            SectorFlowCell(
                week_start=info.week_start,
                stock_count=row.stock_count if row is not None else 0,
                turnover_value=row.turnover_value if row is not None else 0.0,
                turnover_share=share,
                turnover_share_change=share - last_share if last_share is not None else None,
                foreign_net_value=row.foreign_net_value if row is not None else None,
                trust_net_value=row.trust_net_value if row is not None else None,
                dealer_net_value=row.dealer_net_value if row is not None else None,
                total_net_value=row.total_net_value if row is not None else None,
                net_share_of_turnover=net_share,
                return_equal_pct=row.return_equal_pct if row is not None else None,
                return_weighted_pct=row.return_weighted_pct if row is not None else None,
            )
        )
        last_share = share
    return cells


def build_group(
    code: str,
    name: str,
    weeks: list[SectorFlowWeekInfo],
    cells: list[SectorFlowCell],
    rows: dict[date, GroupWeekRow],
    holder: tuple[float, int] | None,
) -> SectorFlowGroup:
    complete = [(info, cell) for info, cell in zip(weeks, cells, strict=True) if not info.partial]
    known_cells = [cell for _, cell in complete if cell.total_net_value is not None]
    known = len(known_cells)
    buy = sum(1 for cell in known_cells if (cell.total_net_value or 0) > 0)
    sell = sum(1 for cell in known_cells if (cell.total_net_value or 0) < 0)
    net_total = sum(cell.total_net_value or 0.0 for cell in known_cells) if known_cells else None
    flow_turnover = sum(
        rows[cell.week_start].flow_turnover for cell in known_cells if cell.week_start in rows
    )
    share_change = (
        complete[-1][1].turnover_share - complete[0][1].turnover_share
        if len(complete) >= 2
        else None
    )
    run_up = chain_pct([cell.return_equal_pct for _, cell in complete])
    score = (buy - sell) / known if known >= MIN_WEEKS else None
    latest = next((cell.stock_count for cell in reversed(cells) if cell.stock_count), 0)
    return SectorFlowGroup(
        code=code,
        name=name,
        stock_count=latest,
        cells=cells,
        known_weeks=known,
        buy_weeks=buy,
        sell_weeks=sell,
        streak=streak_of([cell.total_net_value for _, cell in complete]),
        cumulative_net_value=net_total,
        cumulative_net_share=(
            net_total / flow_turnover if net_total is not None and flow_turnover > 0 else None
        ),
        share_change=share_change,
        run_up_pct=run_up,
        score=score,
        rank=None,
        signal=classify(known=known, buy=buy, sell=sell, share_change=share_change, run_up=run_up),
        large_holder_change_pts=holder[0] if holder else None,
        large_holder_stocks=holder[1] if holder else 0,
    )


def rank_groups(
    groups: list[SectorFlowGroup],
) -> tuple[list[SectorFlowGroup], list[str], list[str]]:
    """Order the groups by persistence, assign ranks and pick the two short lists.

    Ranked groups come first (score, then cumulative net buying over turnover, then code),
    the rest follow by their latest turnover share.
    """

    def tie(group: SectorFlowGroup) -> float:
        return group.cumulative_net_share if group.cumulative_net_share is not None else 0.0

    ranked = sorted(
        (g for g in groups if g.score is not None),
        key=lambda g: (-(g.score or 0), -tie(g), g.code),
    )
    rest = sorted(
        (g for g in groups if g.score is None),
        key=lambda g: (-(g.cells[-1].turnover_share if g.cells else 0), g.code),
    )
    ordered = [
        g.model_copy(update={"rank": index}) for index, g in enumerate(ranked, start=1)
    ] + rest
    inflow = [g.code for g in ordered if (g.score or 0) > 0 and tie(g) > 0][:LIST_SIZE]
    outflow = [
        g.code
        for g in sorted(
            (g for g in ordered if (g.score or 0) < 0 and tie(g) < 0),
            key=lambda g: (g.score or 0, tie(g), g.code),
        )
    ][:LIST_SIZE]
    return ordered, inflow, outflow


def holder_coverage(changes: HolderChanges) -> SectorFlowHolderCoverage:
    return SectorFlowHolderCoverage(
        weeks_available=changes.weeks_available,
        weeks_needed=HOLDER_WEEKS_NEEDED,
        first_date=changes.first_date,
        last_date=changes.last_date,
        ready=changes.weeks_available >= HOLDER_WEEKS_NEEDED,
    )


def stock_entries(rows: list[StockFlowRow]) -> tuple[list[SectorFlowStock], list[SectorFlowStock]]:
    """(top buyers, top sellers) by cumulative net institutional value."""

    def entry(row: StockFlowRow) -> SectorFlowStock:
        return SectorFlowStock(
            symbol=row.symbol,
            name=row.name,
            market=row.market,
            close=row.close,
            net_value=row.net_value,
            net_share_of_turnover=(
                row.net_value / row.flow_turnover if row.flow_turnover > 0 else None
            ),
            window_return_pct=row.return_pct,
            turnover_value=row.turnover_value,
        )

    buyers = sorted((r for r in rows if r.net_value > 0), key=lambda r: (-r.net_value, r.symbol))
    sellers = sorted((r for r in rows if r.net_value < 0), key=lambda r: (r.net_value, r.symbol))
    return (
        [entry(r) for r in buyers[:DETAIL_STOCKS]],
        [entry(r) for r in sellers[:DETAIL_STOCKS]],
    )


# ------------------------------------------------------------------------- service
class _Window:
    """The data behind one request, before the groups are assembled."""

    def __init__(
        self,
        weeks: list[SectorFlowWeekInfo],
        previous: MarketWeekRow | None,
        groups: list[GroupWeekRow],
        holders: HolderChanges,
        start: date,
        end: date | None,
        known_by: datetime,
    ) -> None:
        self.weeks = weeks
        self.previous = previous
        self.groups = groups
        self.holders = holders
        self.start = start
        self.end = end
        self.known_by = known_by


class SectorFlowService:
    def __init__(self, repository: SectorFlowRepository, *, clock=None) -> None:
        self.repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))

    async def _cache_key(self, as_of: date | None, now: datetime) -> tuple[Any, ...]:
        """Identifies one answer: store, row fingerprint, as-of, newest rows released."""
        version = await self.repository.market_data_version()
        released = (
            as_of is not None
            or version.newest_available_at is None
            or version.newest_available_at <= now
        )
        return (self.repository.cache_namespace, version.fingerprint, as_of, released)

    def _cutoff(self, as_of: date | None, now: datetime) -> tuple[date | None, datetime, date]:
        """(end date or None, ``known_by``, reference date) for the as-of request."""
        today = now.astimezone(TAIPEI).date()
        if as_of is None or as_of >= today:
            return None, now, today
        return as_of, datetime.combine(as_of, time.max, TAIPEI), as_of

    async def _window(self, weeks: int, as_of: date | None, now: datetime) -> _Window | None:
        end, known_by, reference = self._cutoff(as_of, now)
        mondays = await self.repository.sector_flow_weeks(
            end=end, known_by=known_by, limit=weeks + 1
        )
        if not mondays:
            return None
        start = min(mondays)
        market = await self.repository.sector_flow_market(start=start, end=end, known_by=known_by)
        infos = week_infos(market, reference=reference)
        if not infos:
            return None
        # The oldest week of the request only supplies the "change" of the first shown one.
        shown = infos[-weeks:]
        before = infos[-weeks - 1].week_start if len(infos) > weeks else None
        previous = next((row for row in market if row.week_start == before), None)
        groups = await self.repository.sector_flow_groups(start=start, end=end, known_by=known_by)
        holders = await self.repository.sector_flow_holders(
            start=shown[0].week_start, end=end, known_by=known_by
        )
        return _Window(shown, previous, groups, holders, start, end, known_by)

    @staticmethod
    def _assemble(window: _Window) -> list[SectorFlowGroup]:
        shown = {info.week_start for info in window.weeks}
        by_code: dict[str, dict[date, GroupWeekRow]] = {}
        names: dict[str, str] = {}
        previous_rows: dict[str, GroupWeekRow] = {}
        for row in window.groups:
            names[row.code] = row.name
            if row.week_start in shown:
                by_code.setdefault(row.code, {})[row.week_start] = row
            elif window.previous is not None and row.week_start == window.previous.week_start:
                previous_rows[row.code] = row
        holders = {item.code: (item.change_pts, item.stock_count) for item in window.holders.groups}
        previous_market = window.previous.turnover_value if window.previous is not None else 0.0
        out: list[SectorFlowGroup] = []
        for code, rows in by_code.items():
            before = previous_rows.get(code)
            previous_share = (
                (before.turnover_value / previous_market if before is not None else 0.0)
                if window.previous is not None and previous_market > 0
                else None
            )
            cells = build_cells(window.weeks, rows, previous_share)
            out.append(build_group(code, names[code], window.weeks, cells, rows, holders.get(code)))
        return out

    async def overview(
        self, *, weeks: int = DEFAULT_WEEKS, as_of: date | None = None
    ) -> SectorFlowOverview:
        if not MIN_WEEKS < weeks <= MAX_WEEKS:
            raise ValueError(f"weeks must be between {MIN_WEEKS + 1} and {MAX_WEEKS}")
        now = self._clock()
        key = await self._cache_key(as_of, now)

        async def compute() -> SectorFlowOverview:
            window = await self._window(weeks, as_of, now)
            if window is None:
                return SectorFlowOverview(
                    as_of=as_of,
                    weeks_requested=weeks,
                    data_through=None,
                    classification_ready=False,
                    backfill_pending=False,
                    weeks=[],
                    groups=[],
                    holders=holder_coverage(HolderChanges(0, None, None, [])),
                    rules=RULES,
                )
            groups, inflow, outflow = rank_groups(self._assemble(window))
            return SectorFlowOverview(
                as_of=as_of,
                weeks_requested=weeks,
                data_through=window.weeks[-1].last_session,
                classification_ready=bool(groups),
                backfill_pending=False,
                weeks=window.weeks,
                groups=groups,
                inflow_codes=inflow,
                outflow_codes=outflow,
                holders=holder_coverage(window.holders),
                rules=RULES,
            )

        result: SectorFlowOverview = await _overview_cache.get_or_compute(
            (*key, "overview", weeks), compute
        )
        pending = await self.repository.has_active_sync_job(SyncJobKind.MARKET)
        return result.model_copy(update={"backfill_pending": pending})

    async def detail(
        self,
        code: str,
        *,
        weeks: int = DEFAULT_WEEKS,
        as_of: date | None = None,
    ) -> SectorFlowDetail:
        """One group's weekly series and the stocks behind its net buying."""
        overview = await self.overview(weeks=weeks, as_of=as_of)
        group = next((g for g in overview.groups if g.code == code), None)
        if group is None or not overview.weeks:
            return SectorFlowDetail(
                as_of=as_of,
                weeks_requested=weeks,
                data_through=overview.data_through,
                backfill_pending=overview.backfill_pending,
                weeks=overview.weeks,
                group=None,
                top_buyers=[],
                top_sellers=[],
                holders=overview.holders,
                rules=RULES,
            )
        now = self._clock()
        key = await self._cache_key(as_of, now)

        async def compute() -> tuple[list[SectorFlowStock], list[SectorFlowStock]]:
            end, known_by, _ = self._cutoff(as_of, now)
            rows = await self.repository.sector_flow_stocks(
                code=code, start=overview.weeks[0].week_start, end=end, known_by=known_by
            )
            return stock_entries(rows)

        buyers, sellers = await _detail_cache.get_or_compute((*key, "stocks", code, weeks), compute)
        return SectorFlowDetail(
            as_of=as_of,
            weeks_requested=weeks,
            data_through=overview.data_through,
            backfill_pending=overview.backfill_pending,
            weeks=overview.weeks,
            group=group,
            top_buyers=buyers,
            top_sellers=sellers,
            holders=overview.holders,
            rules=RULES,
        )
