"""The screener factor study: measure every metric, score and preset against what followed.

Run by the sync worker only (it reads the whole stored history, which takes a while); the API
only reads the stored report. For each sample date it takes the snapshot as it looked then
(``ScreenerSnapshotService.build`` reads nothing published after that day), measures the
forward returns of the stocks over the next 5 / 20 / 60 sessions and summarizes them. Nothing
here changes a score or a preset: it is a record of the past, not a prediction.

Building a snapshot is the slow part, so each is stored as soon as it is built and kept for
later runs while it still holds (``factor_study_inputs``): an interrupted run continues where
it stopped, and a new week or an older one only adds its own date. The stored days belong to a
batch, and a report is published only after its batch holds every one of its dates.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from statistics import median
from uuid import UUID

import numpy as np
from pydantic import BaseModel

from quant_signal.application.factor_study_benchmark import (
    ETF_SYMBOL,
    benchmark_records,
    cap_weighted,
    etf_forwards,
)
from quant_signal.application.factor_study_inputs import (
    StudyRepository,
    gained_full_history,
    input_fingerprints,
    input_totals,
    settled_time,
    snapshot_definition,
)
from quant_signal.application.factor_study_ports import (
    FactorStudyRepository,
    StoredSnapshot,
    StudyPostponed,
)
from quant_signal.application.ports import QuantRepository
from quant_signal.application.screener import (
    MARKETS,
    PRESETS,
    ScreenerSnapshotService,
    SnapshotRow,
    market_day_complete,
    select_rows,
    snapshot_value,
)
from quant_signal.domain.factor_study import (
    BenchmarkDay,
    CurvePoint,
    FactorStudyReport,
    MetricRecord,
    SelectionRecord,
    SizeRecord,
    StudyCurve,
    StudyParams,
)
from quant_signal.domain.models import MarketSession
from quant_signal.quant import factor_study as maths
from quant_signal.quant.panel_history import count_values, history_start
from quant_signal.quant.portfolio_backtest import Rebalance, simulate
from quant_signal.quant.screener import METRICS, SCORE_KEYS, VERSION, daily_returns
from quant_signal.quant.strategy_panel import PanelRow, decode_day, encode_day

logger = logging.getLogger(__name__)

TOP_N = 20  # the list size measured for every preset
# Larger cuts of the same lists, measured next to the main record: a 20-stock list is small
# enough for a few stocks to decide its result, so the page also says what a longer one did.
WIDER_SIZES = (50, 100)
KEEP_REPORTS = 8
HOLD_SESSIONS = 20  # the equity curves rebalance every this many sessions
MIN_CURVE_PERIODS = 6  # holding periods a curve needs before it is shown

# Presets whose rules were chosen after looking at the history up to that day: their record up
# to it is in-sample (it flatters them), only the sample dates after it are a fair test.
PRESET_DESIGNED_ON = {
    "potential": date(2026, 12, 5),
    "potential_early": date(2026, 12, 7),
    "revenue_surprise": date(2026, 12, 23),
    "chip_momentum": date(2026, 12, 23),
}
# The picks' own figures a preset record reports as "already risen when chosen": the horizon
# they are stored under and the snapshot metric (a return over that many sessions, percent).
ENTRY_METRICS = ((20, "ret_20d"), (60, "ret_60d"))
ALL_SESSIONS = 1_000_000  # "every stored session" for the calendar and history reads
# Extra dates read before a bounded calendar: days only one market published are in the
# calendar but are not sessions, and the oldest session is compared with the one before it.
CALENDAR_MARGIN = 10

# A report whose inputs have grown by ``INPUT_GROWTH`` days (a week adds about five) is
# redone once nothing has been fetched for ``INPUT_QUIET``; while a fill that lasts days is
# still at work, it is extended every ``EXTEND_EVERY`` instead of waiting for the end.
INPUT_GROWTH = 10
INPUT_QUIET = timedelta(minutes=20)
EXTEND_EVERY = timedelta(hours=24)


# Fixed caveats shown next to every report (API ``notes``, the screener page).
STUDY_NOTES = [
    "過去表現是用歷史資料回算的結果，不代表未來，也不是投資建議。",
    "超額報酬是相對同一天全體流動股票（20 日均成交值 2,000 萬元以上）平均報酬的差距；"
    "大盤下跌時，超額為正仍可能是虧損。",
    "買進以訊號隔一個交易日的收盤價計算；只有『不重疊期間』的數字扣除了一次來回約 0.585% 的"
    "手續費與證交稅，未計滑價。",
    "名單照選股頁的條件取前 20 檔，各策略的成交值門檻不同，可能含成交值低於 2,000 萬元的"
    "股票，實際買賣的價差會比大型股大。持有期間停止交易或下市的股票，停止後以報酬 0 計算，"
    "實際結果可能更差。",
    "取樣日是每週最後一個交易日。資金曲線是把名單前 20 檔等權重買進、每 4 週換股一次"
    "（約 20 個交易日，遇連假較少），並扣除每次買賣的手續費與證交稅；對照的是同一天全體"
    "流動股票等權重持有、同樣日期調整、不計成本。",
    "樣本期間有限，數字會隨資料累積而改變。",
]
SHORT_SAMPLE_YEARS = 3  # a shorter sample is said to cover few kinds of market


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def period_note(first: date, last: date) -> str:
    """How long the sample behind a result is, from its first and last sample date."""
    years = (last - first).days / 365.25
    caveat = "涵蓋的市況有限，" if years < SHORT_SAMPLE_YEARS else ""
    return (
        f"樣本是 {first.isoformat()} 到 {last.isoformat()} 的取樣日，約 {years:.1f} 年；"
        f"{caveat}數字會隨資料累積而改變。"
    )


def study_notes(report: FactorStudyReport | None) -> list[str]:
    """``STUDY_NOTES``, the last one saying which period ``report`` covers."""
    if report is None:
        return list(STUDY_NOTES)
    return [*STUDY_NOTES[:-1], period_note(report.params.first_day, report.params.last_day)]


Totals = dict[str, tuple[int, datetime | None]]


def inputs_gained(recorded: dict[str, int], totals: Totals) -> bool:
    """True when an input has at least ``INPUT_GROWTH`` more days than the report saw."""
    return any(
        days - recorded.get(dataset, 0) >= INPUT_GROWTH for dataset, (days, _) in totals.items()
    )


def inputs_quiet(totals: Totals, now: datetime) -> bool:
    """True when no input fetched a day in the last ``INPUT_QUIET``."""
    newest = max((at for _, at in totals.values() if at is not None), default=None)
    return newest is None or now - newest >= INPUT_QUIET


def inputs_grown(recorded: dict[str, int], totals: Totals, now: datetime) -> bool:
    """True when the inputs have grown and what was filling them has gone quiet."""
    return inputs_gained(recorded, totals) and inputs_quiet(totals, now)


def study_rules() -> str:
    """A fingerprint of what the study measures for the presets: each one's filters, order and
    design date, and the list size. A report made under other rules is redone."""
    spec = {
        "top_n": TOP_N,
        # The stored panel holds these, so a new metric needs a new run.
        "metrics": sorted(metric.key for metric in METRICS),
        "wider": list(WIDER_SIZES),
        "entry": [list(item) for item in ENTRY_METRICS],
        "presets": [
            [
                preset["key"],
                preset["sort"],
                preset["order"],
                preset["filters"],
                preset["exclude_risk"],
                str(PRESET_DESIGNED_ON.get(preset["key"], "")),
            ]
            for preset in PRESETS
        ],
    }
    text = json.dumps(spec, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


async def study_due(repository: StudyRepository, now: datetime | None = None) -> bool:
    """True when there is no report for the current screener version, when the newest one has
    no stored panel days or no record of how far back each metric goes, when the presets'
    rules (``study_rules``) or the way snapshots are built (``snapshot_definition``) have
    changed since it, when at least ``STEP`` complete sessions have passed since its
    ``as_of``, when an input has grown (see ``INPUT_GROWTH``), or when it kept outdated
    snapshots and the inputs have gone quiet."""
    latest = await repository.latest_factor_study(VERSION)
    if latest is None:
        return True
    if await repository.panel_day_count(latest.id) != latest.params.sample_dates:
        # none: stored before the strategy lab existed; some: a publish went wrong
        return True
    if latest.history is None:
        return True  # computed before each metric's history was recorded
    if latest.rules != study_rules():
        return True  # a preset was added or changed: its record and curve are not there yet
    if latest.definition != snapshot_definition():
        return True
    calendar = await repository.market_session_calendar(date.max, maths.STEP * 4)
    newer = {
        item.trading_date
        for items in calendar.values()
        for item in items
        if item.trading_date > latest.as_of and market_day_complete(calendar, item.trading_date)
    }
    if len(newer) >= maths.STEP:
        return True
    now = now or datetime.now(UTC)
    totals = await input_totals(repository)
    if inputs_gained(latest.inputs or {}, totals):
        return inputs_quiet(totals, now) or now - latest.computed_at >= EXTEND_EVERY
    return latest.stale_dates > 0 and inputs_quiet(totals, now)


class ScreenerStudyResponse(BaseModel):
    report: FactorStudyReport | None
    notes: list[str]


async def latest_study(repository: FactorStudyRepository) -> ScreenerStudyResponse:
    """The stored report for the current screener version (older versions are never served)."""
    report = await repository.latest_factor_study(VERSION)
    return ScreenerStudyResponse(report=report, notes=study_notes(report))


def _weekdays(first: date, last: date) -> int:
    """Weekdays from ``first`` to ``last``: at least the stored sessions in that span, since
    only weekdays are ever fetched."""
    return int(np.busday_count(first, last + timedelta(days=1))) if last >= first else 0


async def complete_sessions(
    repository: QuantRepository,
    first_day: date | None = None,
    last_day: date | None = None,
    newest: int | None = None,
) -> list[date]:
    """Every stored session both markets published completely, oldest first.

    TW and TWO each report their own rows; ``market_day_complete`` needs both, so a
    session in this list exists for every stock whatever its market. ``first_day`` and
    ``last_day`` bound the list, ``newest`` keeps only that many of the latest sessions;
    with ``newest`` or with both bounds only that part of the calendar is read (the stored
    history can be several times longer).
    """
    limit = ALL_SESSIONS
    if newest is not None:
        limit = newest + CALENDAR_MARGIN
    elif first_day is not None and last_day is not None:
        limit = _weekdays(first_day, last_day) + CALENDAR_MARGIN
    calendar = await repository.market_session_calendar(last_day or date.max, limit)
    found = _complete_days(calendar)
    if first_day is not None:
        found = [day for day in found if day >= first_day]
    return found if newest is None else found[-newest:]


def _complete_days(calendar: dict[str, list[MarketSession]]) -> list[date]:
    """``market_day_complete`` over every date of ``calendar``, in one pass."""
    days = sorted({item.trading_date for items in calendar.values() for item in items})
    by_market = {market: {i.trading_date: i for i in items} for market, items in calendar.items()}
    previous: dict[str, MarketSession] = {}
    found: list[date] = []
    for day in days:
        pairs = {market: by_market.get(market, {}).get(day) for market in MARKETS}
        alone = {
            market: [item for item in (previous.get(market), current) if item is not None]
            for market, current in pairs.items()
        }
        if market_day_complete(alone, day):
            found.append(day)
        previous.update({market: item for market, item in pairs.items() if item is not None})
    return found


async def forward_returns(
    repository: QuantRepository, sessions: list[date], entries: list[int]
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Per symbol an array ``[sample date, horizon]`` of forward returns (nan = unknown),
    and per symbol its daily returns aligned to ``sessions`` (nan where it has no row).

    One streaming pass over the history; only the finished arrays are kept. A holding of
    sample date *d* starts at the close of ``d + LAG`` and earns the returns of the
    sessions after it, never the entry session's own or the snapshot day's.
    """
    position = {day: index for index, day in enumerate(sessions)}
    result: dict[str, np.ndarray] = {}
    daily_by_symbol: dict[str, np.ndarray] = {}
    # Rows before the first session are never used, so they are not read either (the stored
    # history can be several times longer than what a study covers).
    async for symbol, _name, _market, rows in repository.iter_market_histories(
        sessions[-1], _weekdays(sessions[0], sessions[-1])
    ):
        aligned = _aligned_returns(rows, sessions, position)
        table = np.full((len(entries), len(maths.HORIZONS)), np.nan)
        for s, entry in enumerate(entries):
            for h, horizon in enumerate(maths.HORIZONS):
                value = maths.forward_return(aligned, entry, horizon)
                if value is not None:
                    table[s, h] = value
        result[symbol] = table
        daily_by_symbol[symbol] = aligned
    return result, daily_by_symbol


def _aligned_returns(
    rows: list[tuple], sessions: list[date], position: dict[date, int]
) -> np.ndarray:
    """One instrument's daily returns on ``sessions`` (nan where it has no row), from its
    ``(date, close, change, ...)`` rows."""
    close = np.array([np.nan if row[1] is None else row[1] for row in rows], dtype=float)
    change = np.array([np.nan if row[2] is None else row[2] for row in rows], dtype=float)
    daily = daily_returns(close, change)
    aligned = np.full(len(sessions), np.nan)
    carried = 1.0  # the moves on stored days that are not complete sessions
    for row, value in zip(rows, daily, strict=True):
        index = position.get(row[0])
        if index is None:
            # A day only one market published is not in ``sessions``, but the stock
            # still moved: carry the move into its next session, or it is lost.
            if row[0] > sessions[0] and math.isfinite(value):
                carried *= 1.0 + value
            continue
        aligned[index] = (1.0 + value) * carried - 1.0 if math.isfinite(value) else value
        carried = 1.0
    return aligned


@dataclass
class _Plan:
    """What one run has to do about the stored snapshots."""

    definition: str
    inputs: dict[date, str]  # per sample date, the fingerprint of what it can see now
    kept: dict[date, UUID]  # per date whose stored snapshot is used, the batch holding it
    build: list[date]
    stale: int  # kept although its inputs have grown


class FactorStudyService:
    def __init__(
        self,
        repository: StudyRepository,
        screener: ScreenerSnapshotService,
        *,
        clock: Callable[[], datetime] | None = None,
        release: Callable[[], Awaitable[None]] | None = None,
        should_stop: Callable[[], bool] | None = None,
        max_sessions: int | None = None,
    ) -> None:
        """``release`` is awaited between sample dates so that a long run does not keep one
        database transaction (and its table locks) open; ``should_stop`` is asked at the same
        points and ends the run without a report (the worker passes "the market has opened").
        ``max_sessions`` limits the study to that many of the newest sessions (``None``:
        everything stored).
        """
        self.repository = repository
        self.screener = screener
        self.max_sessions = max_sessions
        self._clock = clock or (lambda: datetime.now(UTC))
        self._release = release
        self._should_stop = should_stop or (lambda: False)

    async def _pause(self) -> bool:
        """End the read transaction and yield; True when the run should stop."""
        if self._release is not None:
            await self._release()
        await asyncio.sleep(0)
        return self._should_stop()

    async def complete_sessions(self) -> list[date]:
        """Every stored session both markets published completely, oldest first."""
        return await complete_sessions(self.repository, newest=self.max_sessions)

    async def forward_returns(
        self, sessions: list[date], entries: list[int]
    ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
        """See the module-level ``forward_returns``."""
        return await forward_returns(self.repository, sessions, entries)

    async def _plan(
        self,
        calendar: dict[str, list[MarketSession]],
        days: list[date],
        quiet: bool,
        definition: str,
        stored: dict[date, StoredSnapshot],
    ) -> _Plan:
        """Which of ``days`` need a snapshot built. While data is still being fetched, an
        outdated one is kept (rebuilding it would be undone by the next fetch), except when
        its date has just gained the full price look-back. One built before its date's data
        had settled (``settled_time``) is never kept."""
        prints = await input_fingerprints(self.repository, calendar, days)
        plan = _Plan(definition, {day: prints[day].text for day in days}, {}, [], 0)
        for day in days:
            held = stored.get(day)
            if held is not None and held.computed_at < settled_time(day):
                held = None
            if held is not None and held.inputs != plan.inputs[day]:
                if quiet or gained_full_history(held.inputs, prints[day]):
                    held = None
                else:
                    plan.stale += 1
            if held is None:
                plan.build.append(day)
            else:
                plan.kept[day] = held.batch
        return plan

    async def _build(self, plan: _Plan, batch: UUID) -> bool:
        """Build and store the missing snapshots one date at a time; False when stopped."""
        for done, day in enumerate(plan.build, start=1):
            rows = await self.screener.build(day)
            if rows:
                payload = await asyncio.to_thread(encode_day, rows)
                await self.repository.save_panel_day(
                    batch,
                    VERSION,
                    day,
                    payload,
                    len(rows),
                    self._clock(),
                    definition=plan.definition,
                    inputs=plan.inputs[day],
                )
                plan.kept[day] = batch
            del rows
            if await self._pause():
                logger.info("factor study: stopped, %d of %d built", done, len(plan.build))
                return False
        return True

    async def _etf_returns(self, sessions: list[date]) -> np.ndarray:
        rows = await self.repository.list_etf_rows(
            [ETF_SYMBOL], as_of=sessions[-1], sessions=_weekdays(sessions[0], sessions[-1])
        )
        position = {day: index for index, day in enumerate(sessions)}
        return _aligned_returns(
            [(row.trading_date, row.close, row.change) for row in rows], sessions, position
        )

    async def run(self) -> FactorStudyReport | None:
        """Bring the stored snapshots up to date, then measure all of them and publish.

        ``StudyPostponed`` when it cannot start now. Only one run goes at a time: each run
        deletes the stored days of the others when it publishes."""
        async with self.repository.study_lock() as held:
            if not held:
                raise StudyPostponed("another factor study run is still going")
            return await self._run()

    async def _run(self) -> FactorStudyReport | None:
        started = time.monotonic()
        report_id = uuid.uuid4()  # also the batch the stored snapshots of this report belong to
        # First, so that a database that is not ready for it fails before the slow reads.
        definition = snapshot_definition()
        stored = await self.repository.stored_snapshots(definition)
        # Read before any snapshot is built: days fetched while the run is under way are not
        # counted as seen, so they still make the next run due.
        totals = await input_totals(self.repository)
        inputs = {dataset: days for dataset, (days, _) in totals.items()}
        calendar = await self.repository.market_session_calendar(date.max, ALL_SESSIONS)
        sessions = _complete_days(calendar)
        if self.max_sessions is not None:
            sessions = sessions[-self.max_sessions :]
        indexes = maths.sample_indexes(sessions)
        if len(indexes) < maths.MIN_DATES:
            logger.info(
                "factor study: %d sample dates (need %d), nothing computed",
                len(indexes),
                maths.MIN_DATES,
            )
            return None
        plan = await self._plan(
            calendar,
            [sessions[i] for i in indexes],
            inputs_quiet(totals, self._clock()),
            definition,
            stored,
        )
        del calendar
        logger.info(
            "factor study: %d sample dates, %d to build, %d stored (%d outdated)",
            len(indexes),
            len(plan.build),
            len(plan.kept),
            plan.stale,
        )
        if await self._pause() or not await self._build(plan, report_id):
            return None

        used = sorted(plan.kept)
        if len(used) < maths.MIN_DATES:
            logger.info("factor study: only %d sample dates had a snapshot", len(used))
            return None
        position = {day: index for index, day in enumerate(sessions)}
        entries = [position[day] + maths.LAG for day in used]
        forwards, daily = await self.forward_returns(sessions, entries)
        etf = await self._etf_returns(sessions)
        if await self._pause():
            logger.info("factor study: stopped before measuring")
            return None

        horizons = maths.HORIZONS
        score_keys = ["composite", *SCORE_KEYS]
        metric_keys = [metric.key for metric in METRICS if metric.kind == "number"]
        acc = _Accumulator(
            score_keys,
            metric_keys,
            history_keys=[*score_keys, *(m.key for m in METRICS if m.kind != "text")],
        )
        benchmarks: list[BenchmarkDay] = []
        for sample, day in enumerate(used):
            payload = await self.repository.load_panel_day(plan.kept[day], day)
            if payload is None:
                logger.warning("factor study: the snapshot of %s is gone, nothing published", day)
                return None
            weighted = await asyncio.to_thread(acc.add_stored_day, day, payload, sample, forwards)
            benchmarks.append(
                BenchmarkDay(
                    day=day,
                    cap_weighted_pct=weighted,
                    etf_0050_pct=etf_forwards(etf, entries[sample]),
                )
            )
            del payload
            if await self._pause():
                logger.info("factor study: stopped while measuring")
                return None
        split_day = used[maths.split_index(len(used))]

        metrics: list[MetricRecord] = []
        for key in [*score_keys, *metric_keys]:
            kind = "score" if key in score_keys else "metric"
            for horizon in horizons:
                summary = maths.summarize_metric(
                    key,
                    horizon,
                    acc.metric_days.get((key, horizon), []),
                    split_day=split_day,
                    positions=position,
                )
                if summary is not None:
                    metrics.append(
                        MetricRecord(
                            kind=kind,
                            **{
                                **summary.__dict__,
                                "bucket_excess_pct": list(summary.bucket_excess_pct),
                            },
                        )
                    )
        presets: list[SelectionRecord] = []
        for preset in PRESETS:
            for horizon in horizons:
                selection = maths.summarize_selection(
                    preset["key"],
                    horizon,
                    acc.pick_days.get((preset["key"], horizon), []),
                    split_day=split_day,
                    positions=position,
                )
                if selection is not None:
                    presets.append(
                        SelectionRecord(
                            **selection.__dict__,
                            **_after_design(
                                PRESET_DESIGNED_ON.get(preset["key"]),
                                acc.pick_days.get((preset["key"], horizon), []),
                            ),
                            **acc.entry_rise(preset["key"]),
                        )
                    )
        curves = await asyncio.to_thread(
            build_curves, sessions, daily, acc.universe_days, acc.list_days
        )

        report = FactorStudyReport(
            id=report_id,
            version=VERSION,
            as_of=used[-1],
            computed_at=self._clock(),
            params=StudyParams(
                # sessions between two sample dates, as it came out (holiday weeks are shorter)
                step=round(median(b - a for a, b in pairwise(entries))),
                lag=maths.LAG,
                horizons=list(horizons),
                buckets=maths.BUCKETS,
                min_turnover=maths.MIN_TURNOVER,
                top_n=TOP_N,
                cost_pct=maths.COST_PCT,
                early_share=maths.EARLY_SHARE,
                first_day=used[0],
                last_day=used[-1],
                split_day=split_day,
                sample_dates=len(used),
            ),
            universe_names=int(median(acc.universe_sizes)) if acc.universe_sizes else 0,
            universe_return_pct={
                str(h): round(float(np.mean(values)) * 100, 4)
                for h, values in acc.universe_means.items()
                if values
            },
            metrics=metrics,
            presets=presets,
            curves=curves,
            history=acc.history(used),
            inputs=inputs,
            universe_entry_ret_pct=acc.universe_entry_rise(),
            preset_sizes=acc.size_records(split_day),
            rules=study_rules(),
            definition=plan.definition,
            stale_dates=plan.stale,
            benchmarks=benchmarks,
            benchmark_summary=benchmark_records(benchmarks, acc.universe_by_day),
        )
        # The batch is complete before the report that points at it exists: readers never
        # see a report with only part of its dates.
        await self.repository.copy_panel_days(report_id, plan.kept)
        copied = await self.repository.panel_day_count(report_id)
        if copied != len(used):
            # a source was deleted under us: keep the previous report and its days
            logger.error(
                "factor study: %d of %d snapshots in the new batch, nothing published",
                copied,
                len(used),
            )
            return None
        await self.repository.save_factor_study(report)
        await self.repository.prune_factor_studies(VERSION, KEEP_REPORTS)
        # Only the published batch is kept; it holds everything a later run can reuse.
        await self.repository.prune_panel(report.id)
        logger.info(
            "factor study: %d sample dates, %d metric records, %d preset records, "
            "%d curves in %.1fs",
            len(used),
            len(metrics),
            len(presets),
            len(curves),
            time.monotonic() - started,
        )
        return report


class _Accumulator:
    """The per-date results of one run; ``add_day`` keeps only numbers, never the rows."""

    def __init__(
        self,
        score_keys: list[str],
        metric_keys: list[str],
        *,
        history_keys: list[str] | None = None,
    ) -> None:
        self.keys = [*score_keys, *metric_keys]
        # Per key, how many stocks had a value on each sample date added so far.
        self.value_counts: dict[str, list[int]] = {key: [] for key in history_keys or self.keys}
        self.metric_days: dict[tuple[str, int], list[maths.MetricDay]] = {}
        self.pick_days: dict[tuple[str, int], list[maths.PickDay]] = {}
        self.universe_means: dict[int, list[float]] = {h: [] for h in maths.HORIZONS}
        self.universe_sizes: list[int] = []  # at the 20-session horizon
        self.universe_by_day: dict[tuple[date, int], float] = {}
        # What was held: the universe and every preset's list, per sample date (symbols only).
        self.universe_days: list[tuple[date, tuple[str, ...]]] = []
        self.list_days: dict[str, list[tuple[date, tuple[str, ...]]]] = {}
        # Per (preset, metric of ENTRY_METRICS) and for the universe per metric: the stocks'
        # values on each sample date, to say how far a list had risen when it was chosen.
        # Per (preset, list size of WIDER_SIZES, horizon): the longer list measured per date.
        self.wider_days: dict[tuple[str, int, int], list[maths.PickDay]] = {}
        self.entry_values: dict[tuple[str, str], list[list[object]]] = {}
        self.universe_entry: dict[str, list[list[object]]] = {}
        self._score_keys = set(score_keys)

    def add_stored_day(
        self, day: date, payload: bytes, sample: int, forwards: dict[str, np.ndarray]
    ) -> dict[str, float]:
        """``add_day`` on a stored snapshot; returns the date's cap-weighted returns. Every
        date is measured from the stored form, so one built by this run and one kept from an
        earlier run give the same numbers."""
        rows = decode_day(payload)
        self.add_day(day, rows, sample, forwards)
        missing = np.full(len(maths.HORIZONS), np.nan)
        grid = np.array(
            [forwards[row.symbol][sample] if row.symbol in forwards else missing for row in rows]
        )
        return cap_weighted(rows, grid)

    def add_day(
        self,
        day: date,
        rows: list[SnapshotRow] | list[PanelRow],
        sample: int,
        forwards: dict[str, np.ndarray],
    ) -> None:
        no_forward = np.full(len(maths.HORIZONS), np.nan)
        grid = np.array(
            [forwards[row.symbol][sample] if row.symbol in forwards else no_forward for row in rows]
        )
        index_of = {row.symbol: i for i, row in enumerate(rows)}
        member = [i for i, row in enumerate(rows) if _in_universe(row)]
        universe = [rows[i] for i in member]
        # Each preset's list is the same on every horizon: select once, per date. A stock the
        # preset cannot rank (no value to sort by) is not a pick, so it never fills the list
        # (the screener page lists such stocks last; a measured list must not).
        ranked = {
            preset["key"]: select_rows(
                rows,
                filters=preset["filters"],
                sort=preset["sort"],
                order=preset["order"],
                exclude_risk=preset["exclude_risk"],
                accept=lambda row, sort=preset["sort"]: (
                    _finite_number(snapshot_value(row, sort)) is not None
                ),
                limit=max(TOP_N, *WIDER_SIZES),
            )
            for preset in PRESETS
        }
        # The rows are sorted before the cut, so every shorter list is the start of this one.
        lists = {key: picked[:TOP_N] for key, picked in ranked.items()}
        self.universe_days.append((day, tuple(row.symbol for row in universe)))
        # Counted over every stock a list may hold, liquid or not: a date with fewer than
        # MIN_PICKS values cannot give any rule that reads the metric a measurable list.
        selectable = [row for row in rows if "disposition" not in row.flags]
        counted = count_values(selectable, list(self.value_counts), snapshot_value)
        for key, count in counted.items():
            self.value_counts[key].append(count)
        for key, picked in lists.items():
            self.list_days.setdefault(key, []).append((day, tuple(row.symbol for row in picked)))
        for _, metric in ENTRY_METRICS:
            self.universe_entry.setdefault(metric, []).append(
                [row.metrics.get(metric) for row in universe]
            )
            for key, picked in lists.items():
                self.entry_values.setdefault((key, metric), []).append(
                    [row.metrics.get(metric) for row in picked]
                )
        columns = {key: self._column(key, universe) for key in self.keys}
        for h, horizon in enumerate(maths.HORIZONS):
            known = [None if math.isnan(value) else float(value) for value in grid[:, h]]
            universe_fw = [known[i] for i in member]
            present = [value for value in universe_fw if value is not None]
            if present:
                self.universe_means[horizon].append(float(np.mean(present)))
                self.universe_by_day[(day, horizon)] = float(np.mean(present))
                if horizon == 20:
                    self.universe_sizes.append(len(present))
            for key, values in columns.items():
                measured = maths.metric_day(day, values, universe_fw)
                if measured is not None:
                    self.metric_days.setdefault((key, horizon), []).append(measured)
            for key, picked in lists.items():
                result = maths.pick_day(
                    day, [known[index_of[row.symbol]] for row in picked], universe_fw
                )
                if result is not None:
                    self.pick_days.setdefault((key, horizon), []).append(result)
                for size in WIDER_SIZES:
                    wider = maths.pick_day(
                        day,
                        [known[index_of[row.symbol]] for row in ranked[key][:size]],
                        universe_fw,
                    )
                    if wider is not None:
                        self.wider_days.setdefault((key, size, horizon), []).append(wider)

    def history(self, days: list[date]) -> dict[str, date]:
        """Per key, the first of ``days`` (the dates added, in order) on which enough stocks
        have a value; a key that never has is left out."""
        found: dict[str, date] = {}
        for key, counts in self.value_counts.items():
            start = history_start(days, counts)
            if start is not None:
                found[key] = start
        return found

    def size_records(self, split_day: date) -> list[SizeRecord]:
        """The presets' longer lists, summarized like the main records (fewer fields)."""
        records: list[SizeRecord] = []
        for (key, size, horizon), days in self.wider_days.items():
            summary = maths.summarize_selection(key, horizon, days, split_day=split_day)
            if summary is not None:
                records.append(
                    SizeRecord(
                        key=key,
                        top_n=size,
                        horizon=horizon,
                        dates=summary.dates,
                        avg_count=summary.avg_count,
                        excess_pct=summary.excess_pct,
                        win_share=summary.win_share,
                        excess_early_pct=summary.excess_early_pct,
                        excess_late_pct=summary.excess_late_pct,
                    )
                )
        return records

    def entry_rise(self, preset: str) -> dict[str, float | None]:
        """The ``entry_ret_*`` fields of one preset's records (None where no date counts)."""
        found: dict[str, float | None] = {}
        for sessions, metric in ENTRY_METRICS:
            value = maths.median_by_date(self.entry_values.get((preset, metric), []))
            found[f"entry_ret_{sessions}d_pct"] = None if value is None else round(value, 4)
        return found

    def universe_entry_rise(self) -> dict[str, float]:
        """The same figure for the whole universe, keyed by the sessions looked back."""
        found: dict[str, float] = {}
        for sessions, metric in ENTRY_METRICS:
            value = maths.median_by_date(self.universe_entry.get(metric, []))
            if value is not None:
                found[str(sessions)] = round(value, 4)
        return found

    def _column(self, key: str, universe: list[SnapshotRow]) -> list[float | None]:
        if key == "composite":
            return [row.composite for row in universe]
        if key in self._score_keys:
            return [row.scores.get(key) for row in universe]
        return [_finite_number(row.metrics.get(key)) for row in universe]


def _after_design(designed_on: date | None, days: list[maths.PickDay]) -> dict[str, object]:
    """The out-of-sample part of a preset's record: the sample dates after its rules were set."""
    if designed_on is None:
        return {}
    later = [day for day in days if day.day > designed_on]
    excess = [(day.mean_return - day.universe_mean) * 100 for day in later]
    return {
        "designed_on": designed_on,
        "after_design_dates": len(later),
        "excess_after_design_pct": round(float(np.mean(excess)), 4) if excess else None,
    }


def build_curves(
    sessions: list[date],
    daily: dict[str, np.ndarray],
    universe_days: list[tuple[date, tuple[str, ...]]],
    list_days: dict[str, list[tuple[date, tuple[str, ...]]]],
    *,
    min_periods: int = MIN_CURVE_PERIODS,
) -> list[StudyCurve]:
    """The study's curves: every preset's list held for ``HOLD_SESSIONS`` (see
    ``build_hold_curves``)."""
    return build_hold_curves(
        sessions,
        daily,
        universe_days,
        list_days,
        hold_sessions=HOLD_SESSIONS,
        top_n=TOP_N,
        min_periods=min_periods,
    )


def hold_benchmarks(
    sessions: list[date],
    daily: dict[str, np.ndarray],
    universe_days: list[tuple[date, tuple[str, ...]]],
    *,
    hold_sessions: int,
) -> dict[int, np.ndarray]:
    """The universe held with a new list every ``hold_sessions`` and no costs: per starting
    phase (the sample date the first list is taken on), its return on every session."""
    every = max(hold_sessions // maths.STEP, 1)
    position = {day: index for index, day in enumerate(sessions)}
    benchmarks: dict[int, np.ndarray] = {}
    for phase in range(every):
        held = simulate(
            sessions,
            daily,
            np.zeros(len(sessions)),
            [Rebalance(day=day, picks=symbols) for day, symbols in universe_days[phase::every]],
            lag=maths.LAG,
            buy_cost_pct=0.0,
            sell_cost_pct=0.0,
        )
        if held is None:
            continue
        series = np.zeros(len(sessions))
        for before, after in pairwise(held.points):
            series[position[after.day]] = after.equity / before.equity - 1
        benchmarks[phase] = series
    return benchmarks


def build_hold_curves(
    sessions: list[date],
    daily: dict[str, np.ndarray],
    universe_days: list[tuple[date, tuple[str, ...]]],
    list_days: dict[str, list[tuple[date, tuple[str, ...]]]],
    *,
    hold_sessions: int,
    top_n: int,
    min_periods: int = MIN_CURVE_PERIODS,
    benchmarks: dict[int, np.ndarray] | None = None,
) -> list[StudyCurve]:
    """Each list really held: equal weights, a new list every ``hold_sessions``.

    The list decided after the close of a sample date is bought at the close of the session
    ``LAG`` later and pays the fee and the tax on every purchase and sale. The benchmark is
    the whole universe of the same date held the same way without costs.

    A curve starts on the first sample date the preset lists at least ``MIN_PICKS`` stocks
    (a preset whose data begins later must not sit in cash against a rising benchmark), and
    is left out when fewer than ``min_periods`` holding periods follow. The same rules
    started one, two, ... sample dates later give ``start_excess_pct``: how much of the
    result is the luck of the starting week.

    ``benchmarks`` is what ``hold_benchmarks`` returned for the same sessions, universe and
    holding length (it depends on nothing else, so many lists can share one).
    """
    every = max(hold_sessions // maths.STEP, 1)  # sample dates between two rebalances
    if benchmarks is None:
        benchmarks = hold_benchmarks(sessions, daily, universe_days, hold_sessions=hold_sessions)

    curves: list[StudyCurve] = []
    for key, picked in list_days.items():
        first = next(
            (i for i, (_day, symbols) in enumerate(picked) if len(symbols) >= maths.MIN_PICKS),
            None,
        )
        if first is None:
            continue
        results = []
        for start in range(first, first + every):
            benchmark = benchmarks.get(start % every)
            result = None
            if benchmark is not None and start < len(picked):
                result = simulate(
                    sessions,
                    daily,
                    benchmark,
                    [Rebalance(day=day, picks=symbols) for day, symbols in picked[start::every]],
                    lag=maths.LAG,
                )
            results.append(result)
        main = results[0]
        if main is None or main.periods < min_periods or len(main.points) < 2:
            continue
        points = [*main.points[:: maths.STEP]]
        if points[-1] is not main.points[-1]:
            points.append(main.points[-1])
        curves.append(
            StudyCurve(
                key=key,
                hold_sessions=hold_sessions,
                top_n=top_n,
                rebalances=main.rebalances,
                points=[
                    CurvePoint(day=point.day, equity=point.equity, benchmark=point.benchmark)
                    for point in points
                ],
                total_return_pct=main.total_return_pct,
                benchmark_return_pct=main.benchmark_return_pct,
                excess_return_pct=main.excess_return_pct,
                max_drawdown_pct=main.max_drawdown_pct,
                benchmark_max_drawdown_pct=main.benchmark_max_drawdown_pct,
                avg_turnover=main.avg_turnover,
                cost_paid_pct=main.cost_paid_pct,
                periods=main.periods,
                period_win_share=main.period_win_share,
                start_excess_pct=[
                    later.excess_return_pct for later in results[1:] if later is not None
                ],
            )
        )
    return curves


def _in_universe(row: SnapshotRow) -> bool:
    """Liquid enough and free of risk flags: the stocks every excess return is measured against."""
    turnover = _finite_number(row.metrics.get("avg_turnover_20d"))
    return turnover is not None and turnover >= maths.MIN_TURNOVER and not row.flags
