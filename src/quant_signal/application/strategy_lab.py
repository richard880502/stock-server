"""The strategy lab (策略實驗室): validate a strategy, queue it, backtest it, judge it.

The model only writes the RULES of a stock-screening strategy as JSON. ``parse_strategy``
checks them; ``StrategyBacktest`` runs them on the snapshots the factor study stored (the
"panel") with the same maths the study uses for its presets; ``judge`` writes the verdict from
fixed rules. No model output ever becomes a number or a verdict, and no result is ever fed back
into a prompt. Nothing here places an order.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from functools import cache
from typing import Any
from uuid import UUID

import numpy as np

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.factor_study import (
    _in_universe,
    build_hold_curves,
    complete_sessions,
    forward_returns,
    hold_benchmarks,
)
from quant_signal.application.llm_analysis import LLMClient
from quant_signal.application.screener import SnapshotRow, select_rows, snapshot_value
from quant_signal.application.strategy_lab_ports import StrategyLabRepository, StrategyRunRecord
from quant_signal.domain.factor_study import StudyCurve
from quant_signal.domain.strategy_lab import (
    LabMeta,
    LabMetric,
    LabPanel,
    StrategyFilterOut,
    StrategyHorizon,
    StrategyLimit,
    StrategyPick,
    StrategyResult,
    StrategyRun,
    StrategyRunList,
    StrategyRunSummary,
    StrategySpecOut,
    StrategyVerdict,
    VerdictCheck,
)
from quant_signal.quant import factor_study as maths
from quant_signal.quant.panel_history import min_history_dates, window_start
from quant_signal.quant.screener import FACTOR_LABELS, METRICS, SCORE_KEYS, VERSION
from quant_signal.quant.strategy_panel import PanelRow, decode_day
from quant_signal.quant.strategy_prompt import (
    MAX_GOAL,
    SYSTEM_PROMPT,
    CatalogueEntry,
    build_catalogue,
    build_payload,
    clean_goal,
    key_sets,
)
from quant_signal.quant.strategy_spec import (
    HOLD_CHOICES,
    MAX_FILTERS,
    MAX_TOP,
    MIN_TOP,
    StrategySpec,
    parse_strategy,
)
from quant_signal.quant.strategy_verdict import MIN_PERIODS, Verdict, VerdictInput, judge

logger = logging.getLogger(__name__)

MAX_ACTIVE_RUNS = 3  # queued + running runs one user may have
MAX_RUNS_PER_DAY = 60  # new runs one user may create per Taipei day
MAX_SPEC_CHARS = 6000  # a full real strategy is under 2,000 characters
MAX_ERRORS = 12  # validation problems reported for one proposal
STALE_AFTER = timedelta(minutes=15)  # a run "running" longer than this is put back once
STRATEGY_KEY = "strategy"

LAB_NOTES = [
    "回測用的是『因子成效』研究存下來的歷史選股快照，每個取樣日的條件只用當天以前的資料。",
    "過去表現不代表未來，也不是投資建議；同一份歷史資料測試的策略越多，越可能只是碰巧看起來好。",
    "AI 只負責提出條件，數字和結論都是固定程式算出來的；這裡不會下任何單。",
]

STRATEGY_NOTES = [
    "過去表現是用歷史資料回算的結果，不代表未來，也不是投資建議。",
    "超額報酬是相對同一天全體流動股票（20 日均成交值 2,000 萬元以上）平均報酬的差距；"
    "大盤下跌時，超額為正仍可能是虧損。",
    "買進以訊號隔一個交易日的收盤價計算；只有資金曲線扣除了每次買賣的手續費與證交稅，"
    "未計滑價。持有期間停止交易或下市的股票，停止後以報酬 0 計算，實際結果可能更差。",
    "資金曲線是把名單等權重買進、依持有天數換股，對照的是同一天全體流動股票等權重持有、"
    "同樣日期調整、不計成本。",
    "樣本只有約一年半，且期間以多頭為主，數字會隨資料累積而改變。",
]


# ------------------------------------------------------------------ errors


class LabError(Exception):
    """A refusal with a plain message; ``status`` is the HTTP code the route answers with."""

    status = 400


class LabInvalid(LabError):
    status = 422

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("；".join(self.errors))


class LabUnavailable(LabError):
    status = 409


class LabNotConfigured(LabError):
    status = 503


class LabLimit(LabError):
    status = 429


class LabNotFound(LabError):
    status = 404


class PanelUnavailable(Exception):
    """The stored history a backtest needs is missing or changed (message is for the user)."""


# ------------------------------------------------------------------ catalogue


@cache
def lab_catalogue() -> tuple[CatalogueEntry, ...]:
    """The metrics a strategy may use: every screener metric plus the scores."""
    labels = {"composite": FACTOR_LABELS["composite"][0]}
    labels |= {key: FACTOR_LABELS[key][0] for key in SCORE_KEYS if key in FACTOR_LABELS}
    return build_catalogue(METRICS, labels)


def storable(value: object) -> object:
    """A proposal as it may be stored and shown: Postgres JSONB takes neither a NUL character
    nor a non-finite number, and a model (or a hand-written request) can send both."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {
            storable(key) if isinstance(key, str) else key: storable(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [storable(item) for item in value]
    return value


def parse_spec(raw: object) -> tuple[StrategySpec | None, list[str]]:
    """Validate a proposal that has been through ``storable``. A proposal far larger than any
    real strategy is refused whole, and at most ``MAX_ERRORS`` problems are reported."""
    if isinstance(raw, dict) and len(str(raw)) > MAX_SPEC_CHARS:
        return None, ["策略內容太長：請減少條件或縮短說明"]
    numeric, boolean, sortable = key_sets(lab_catalogue())
    spec, errors = parse_strategy(raw, numeric_keys=numeric, bool_keys=boolean, sort_keys=sortable)
    return spec, errors[:MAX_ERRORS]


def _checked(raw: object, history: PanelHistory | None) -> tuple[StrategySpec | None, list[str]]:
    """``parse_spec``, then whether the stored history can test the rules at all."""
    spec, errors = parse_spec(raw)
    if spec is not None:
        problems = history_problems(spec, history)
        if problems:
            return None, problems[:MAX_ERRORS]
    return spec, errors


def _prompt_history(history: PanelHistory | None) -> dict[str, Any]:
    """What the model is told about the history (nothing when it is not recorded)."""
    if history is None:
        return {}
    return {
        "history_dates": {entry.key: history.dates(entry.key) for entry in lab_catalogue()},
        "sample_dates": len(history.days),
        "min_history_dates": {hold: hold_minimum(hold) for hold in HOLD_CHOICES},
    }


def spec_out(spec: StrategySpec) -> StrategySpecOut:
    """A validated strategy in display form (labels and units from the catalogue)."""
    by_key = {entry.key: entry for entry in lab_catalogue()}

    def label(key: str) -> str:
        return by_key[key].label if key in by_key else key

    return StrategySpecOut(
        name=spec.name,
        filters=[
            StrategyFilterOut(
                key=item.key,
                label=label(item.key),
                unit=by_key[item.key].unit if item.key in by_key else "",
                min=item.min,
                max=item.max,
                equals=item.equals,
            )
            for item in sorted(spec.filters, key=lambda entry: entry.key)
        ],
        sort=spec.sort,
        sort_label=label(spec.sort),
        order=spec.order,  # type: ignore[arg-type]
        top_n=spec.top_n,
        hold_sessions=spec.hold_sessions,
        rationale=spec.rationale,
        fingerprint=spec.fingerprint(),
    )


# ------------------------------------------------------------------ the panel


@dataclass(frozen=True)
class PanelState:
    report: Any | None  # the newest FactorStudyReport of the current VERSION
    available: bool

    @property
    def batch(self) -> UUID | None:
        return None if self.report is None else self.report.id


@dataclass(frozen=True)
class PanelHistory:
    """How far back each metric goes in the stored history."""

    days: tuple[date, ...]  # every stored sample date, oldest first
    start: Mapping[str, date]  # per metric key, the first date it has data on

    def dates_from(self, day: date) -> int:
        return sum(1 for item in self.days if item >= day)

    def dates(self, key: str) -> int:
        """Sample dates the metric has data on (0: no usable history)."""
        return self.dates_from(self.start[key]) if key in self.start else 0


async def panel_history(repository: Any, state: PanelState) -> PanelHistory | None:
    """None while nothing can be tested, and for a history stored before this was recorded
    (every metric is then taken to go all the way back, as it was before)."""
    if not state.available or state.report is None or state.report.history is None:
        return None
    days = await repository.panel_days(state.report.id)
    return PanelHistory(days=tuple(days), start=dict(state.report.history))


def spec_keys(spec: StrategySpec) -> list[str]:
    """Every metric the rules read: the filters and the sort."""
    return sorted({item.key for item in spec.filters} | {spec.sort})


def hold_minimum(hold_sessions: int) -> int:
    """The fewest sample dates a strategy held this long needs before it can be judged."""
    return min_history_dates(hold_sessions, step=maths.STEP, min_periods=MIN_PERIODS)


def history_problems(spec: StrategySpec, history: PanelHistory | None) -> list[str]:
    """Why the stored history cannot test these rules (empty: it can, or it is unknown)."""
    if history is None:
        return []
    by_key = {entry.key: entry for entry in lab_catalogue()}

    def name(key: str) -> str:
        return f"「{by_key[key].label}」（{key}）" if key in by_key else key

    keys = spec_keys(spec)
    start, missing = window_start(keys, history.start)
    problems = [
        f"{name(key)}目前還沒有累積足夠的歷史資料，不能用來回測，請改用其他指標" for key in missing
    ]
    if start is None:
        return problems
    have, need = history.dates_from(start), hold_minimum(spec.hold_sessions)
    if have < need:
        late = "、".join(name(key) for key in keys if history.start[key] == start)
        opening = f"{late}從 {start.isoformat()} 才有資料，只有 {have} 個取樣日"
        shorter = [str(hold) for hold in HOLD_CHOICES if hold_minimum(hold) <= have]
        if shorter:
            problems.append(
                f"{opening}；持有 {spec.hold_sessions} 個交易日至少需要 {need} 個取樣日才能判斷，"
                f"請把持有天數改成 {' 或 '.join(shorter)}，或改用歷史較長的指標"
            )
        else:
            problems.append(f"{opening}，還不夠回測，請改用其他指標")
    return problems


async def panel_state(repository: Any) -> PanelState:
    """Available when the newest report has as many stored dates as it has sample dates."""
    report = await repository.latest_factor_study(VERSION)
    if report is None:
        return PanelState(None, False)
    stored = await repository.panel_day_count(report.id)
    return PanelState(report, stored > 0 and stored == report.params.sample_dates)


# ------------------------------------------------------------------ the backtest


@dataclass
class _DayMeasure:
    day: date
    universe: tuple[str, ...]
    picks: tuple[tuple[str, str], ...]  # (symbol, name)
    pick_days: dict[int, maths.PickDay | None]


def _filter_dicts(spec: StrategySpec) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in spec.filters:
        entry: dict[str, Any] = {"key": item.key}
        if item.equals is not None:
            entry["equals"] = item.equals
        else:
            if item.min is not None:
                entry["min"] = item.min
            if item.max is not None:
                entry["max"] = item.max
        out.append(entry)
    return out


def _finite(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def measure_day(
    day: date,
    rows: Sequence[PanelRow | SnapshotRow],
    sample: int,
    forwards: dict[str, np.ndarray],
    spec: StrategySpec,
) -> _DayMeasure:
    """One sample date: the strategy's list and what it earned against the liquid universe.

    Mirrors ``_Accumulator.add_day`` of the factor study, so the same rules measured here and
    there give the same numbers. Only symbols and numbers are returned, never the rows.
    """
    must_be_false = [item.key for item in spec.filters if item.equals is False]

    def accept(row: Any) -> bool:
        if not _finite(snapshot_value(row, spec.sort)):
            return False
        return all(snapshot_value(row, key) is False for key in must_be_false)

    picked = select_rows(
        rows,
        filters=_filter_dicts(spec),
        sort=spec.sort,
        order=spec.order,
        exclude_risk=True,
        accept=accept,
        limit=spec.top_n,
    )
    no_forward = np.full(len(maths.HORIZONS), np.nan)

    def known(row: Any, h: int) -> float | None:
        grid = forwards.get(row.symbol)
        value = (grid[sample] if grid is not None else no_forward)[h]
        return None if math.isnan(value) else float(value)

    universe = [row for row in rows if _in_universe(row)]
    pick_days: dict[int, maths.PickDay | None] = {}
    for h, horizon in enumerate(maths.HORIZONS):
        pick_days[horizon] = maths.pick_day(
            day,
            [known(row, h) for row in picked],
            [known(row, h) for row in universe],
        )
    return _DayMeasure(
        day=day,
        universe=tuple(row.symbol for row in universe),
        picks=tuple((row.symbol, row.name) for row in picked),
        pick_days=pick_days,
    )


def _empty_measure(day: date, universe: tuple[str, ...]) -> _DayMeasure:
    """A date before the strategy's metrics exist: no list, only the universe of the day."""
    return _DayMeasure(
        day=day, universe=universe, picks=(), pick_days=dict.fromkeys(maths.HORIZONS)
    )


def _universe_of(payload: bytes) -> tuple[str, ...]:
    return tuple(row.symbol for row in decode_day(payload) if _in_universe(row))


@dataclass(frozen=True)
class BacktestOutcome:
    result: StrategyResult
    verdict: Verdict
    batch: UUID


@dataclass(frozen=True)
class Market:
    """The price side of one stored history: the same for every strategy tested on it."""

    batch: UUID
    days: tuple[date, ...]  # the stored sample dates
    sessions: list[date]  # every complete session up to the newest sample date
    forwards: dict[str, np.ndarray]  # per symbol [sample date, horizon]
    daily: dict[str, np.ndarray]  # per symbol, aligned to ``sessions``
    # Per sample date read so far, the liquid universe of that date (symbols only).
    universe: dict[date, tuple[str, ...]] = field(default_factory=dict)
    # Per holding length used so far, the universe held that way (``hold_benchmarks``).
    benchmarks: dict[int, dict[int, np.ndarray]] = field(default_factory=dict)


class MarketCache:
    """Keeps the newest history's ``Market`` in memory (about 10 MB) so that only the first
    backtest after a new study, or after a restart, reads every price again. A history never
    changes once it is published, so the batch id is the whole key."""

    def __init__(self) -> None:
        self._held: Market | None = None

    def get(self, batch: UUID) -> Market | None:
        held = self._held
        return held if held is not None and held.batch == batch else None

    def put(self, market: Market) -> None:
        self._held = market


async def load_market(repository: Any, report: Any, days: Sequence[date]) -> Market:
    # Only the sessions the study itself had: prices published after the newest sample date
    # would hold the last list for however long the study has not rerun, and the same rules
    # would give different numbers from one day to the next.
    if not days:
        raise PanelUnavailable("歷史資料剛更新過，這個策略需要重新送出")
    # Nothing before the first sample date is used, and the stored history can be several
    # times longer than what the study covered.
    sessions = [
        day
        for day in await complete_sessions(repository, first_day=min(days))
        if day <= report.as_of
    ]
    position = {day: index for index, day in enumerate(sessions)}
    if any(day not in position for day in days):
        raise PanelUnavailable("歷史資料剛更新過，這個策略需要重新送出")
    entries = [position[day] + maths.LAG for day in days]
    forwards, daily = await forward_returns(repository, sessions, entries)
    return Market(
        batch=report.id, days=tuple(days), sessions=sessions, forwards=forwards, daily=daily
    )


async def warm_market(repository: Any, cache: MarketCache) -> bool:
    """Load the current history's prices ahead of the first backtest; True when it loaded."""
    state = await panel_state(repository)
    if not state.available or state.report is None or cache.get(state.report.id) is not None:
        return False
    cache.put(
        await load_market(repository, state.report, await repository.panel_days(state.report.id))
    )
    return True


class StrategyBacktest:
    """Backtest one validated strategy on the stored history."""

    def __init__(
        self,
        repository: Any,
        *,
        release: Callable[[], Awaitable[None]] | None = None,
        cache: MarketCache | None = None,
    ) -> None:
        """``release`` is awaited between dates so a long run holds no transaction open;
        ``cache`` lets consecutive runs on the same history share the prices."""
        self.repository = repository
        self._release = release
        self._cache = cache

    async def _pause(self) -> None:
        if self._release is not None:
            await self._release()
        await asyncio.sleep(0)

    async def run(self, spec: StrategySpec, *, tried_before: int = 0) -> BacktestOutcome:
        state = await panel_state(self.repository)
        if not state.available or state.report is None:
            raise PanelUnavailable("歷史資料正在重新整理，暫時無法回測，請稍後再試")
        report, batch = state.report, state.report.id
        days = await self.repository.panel_days(batch)
        market = None if self._cache is None else self._cache.get(batch)
        if market is None or list(market.days) != days:
            market = await load_market(self.repository, report, days)
            if self._cache is not None:
                self._cache.put(market)
        await self._pause()

        # The test starts on the first sample date every metric of the rules has data on.
        # Before it no rule that reads those metrics can list MIN_PICKS stocks, so those
        # dates are not read at all: only who was in the universe then is needed, for the
        # benchmark the curve is compared with.
        first, limits = 0, []
        if report.history is not None:
            start, missing = window_start(spec_keys(spec), report.history)
            if start is None:
                names = "、".join(f"「{_label(key)}」" for key in missing)
                raise PanelUnavailable(f"這個策略用到的{names}目前沒有歷史資料，無法回測")
            first = next((i for i, day in enumerate(days) if day >= start), len(days))
            if first >= len(days):
                raise PanelUnavailable("歷史資料剛更新過，這個策略需要重新送出")
            if first > 0:
                limits = [
                    StrategyLimit(key=key, label=_label(key), first_day=report.history[key])
                    for key in spec_keys(spec)
                    if report.history[key] == start
                ]

        measures: list[_DayMeasure] = []
        for sample, day in enumerate(days):
            known = market.universe.get(day)
            if sample < first and known is not None:
                measures.append(_empty_measure(day, known))
                continue
            payload = await self.repository.load_panel_day(batch, day)
            if payload is None:
                raise PanelUnavailable("歷史資料剛更新過，這個策略需要重新送出")
            if sample < first:
                measure = _empty_measure(day, await asyncio.to_thread(_universe_of, payload))
            else:
                measure = await asyncio.to_thread(
                    self._measure, day, payload, sample, market.forwards, spec
                )
            market.universe[day] = measure.universe
            measures.append(measure)
            del payload
            await self._pause()

        benchmarks = market.benchmarks.get(spec.hold_sessions)
        if benchmarks is None:
            # The same for every strategy held this long: worked out once per history.
            benchmarks = await asyncio.to_thread(
                hold_benchmarks,
                market.sessions,
                market.daily,
                [(m.day, m.universe) for m in measures],
                hold_sessions=spec.hold_sessions,
            )
            market.benchmarks[spec.hold_sessions] = benchmarks
        outcome = await asyncio.to_thread(
            self._summarize,
            spec,
            report,
            days,
            market.sessions,
            market.daily,
            measures,
            tried_before,
            first,
            limits,
            benchmarks,
        )
        return BacktestOutcome(result=outcome[0], verdict=outcome[1], batch=batch)

    @staticmethod
    def _measure(
        day: date, payload: bytes, sample: int, forwards: dict[str, np.ndarray], spec: StrategySpec
    ) -> _DayMeasure:
        return measure_day(day, decode_day(payload), sample, forwards, spec)

    @staticmethod
    def _summarize(
        spec: StrategySpec,
        report: Any,
        days: list[date],
        sessions: list[date],
        daily: dict[str, np.ndarray],
        measures: list[_DayMeasure],
        tried_before: int,
        first: int = 0,
        limits: Sequence[StrategyLimit] = (),
        benchmarks: dict[int, np.ndarray] | None = None,
    ) -> tuple[StrategyResult, Verdict]:
        """``days`` is the whole stored history and ``measures`` aligns with it; the strategy
        is tested from ``days[first]`` on (the dates before it hold no list)."""
        tested = days[first:]
        # A test that starts later than the history is split into its own two halves.
        split_day = tested[maths.split_index(len(tested))] if first else report.params.split_day
        horizons: list[StrategyHorizon] = []
        for horizon in maths.HORIZONS:
            summary = maths.summarize_selection(
                STRATEGY_KEY,
                horizon,
                [m.pick_days[horizon] for m in measures if m.pick_days[horizon] is not None],
                split_day=split_day,
            )
            if summary is not None:
                horizons.append(
                    StrategyHorizon(
                        horizon=horizon,
                        dates=summary.dates,
                        avg_count=summary.avg_count,
                        raw_return_pct=summary.raw_return_pct,
                        excess_pct=summary.excess_pct,
                        median_excess_pct=summary.median_excess_pct,
                        win_share=summary.win_share,
                        excess_early_pct=summary.excess_early_pct,
                        excess_late_pct=summary.excess_late_pct,
                        worst_excess_pct=summary.worst_excess_pct,
                        down_market_dates=summary.down_market_dates,
                        excess_down_market_pct=summary.excess_down_market_pct,
                        raw_down_market_pct=summary.raw_down_market_pct,
                    )
                )
        curves = build_hold_curves(
            sessions,
            daily,
            [(m.day, m.universe) for m in measures],
            {STRATEGY_KEY: [(m.day, tuple(symbol for symbol, _ in m.picks)) for m in measures]},
            hold_sessions=spec.hold_sessions,
            top_n=spec.top_n,
            benchmarks=benchmarks,
        )
        curve: StudyCurve | None = curves[0] if curves else None
        with_picks = sum(1 for m in measures[first:] if len(m.picks) >= maths.MIN_PICKS)
        avg_picks = round(float(np.mean([len(m.picks) for m in measures[first:]])), 4)
        result = StrategyResult(
            panel_version=report.version,
            as_of=days[-1],
            first_day=tested[0],
            last_day=days[-1],
            sample_dates=len(tested),
            history_dates=len(days),
            limited_by=list(limits),
            dates_with_picks=with_picks,
            avg_picks=avg_picks,
            horizons=horizons,
            curve=curve,
            latest_picks=[StrategyPick(symbol=s, name=n) for s, n in measures[-1].picks],
            notes=list(STRATEGY_NOTES),
        )
        held = next((h for h in horizons if h.horizon == spec.hold_sessions), None)
        verdict = judge(
            VerdictInput(
                sample_dates=len(tested),
                dates_with_picks=with_picks,
                avg_picks=avg_picks,
                periods=None if curve is None else curve.periods,
                total_return_pct=None if curve is None else curve.total_return_pct,
                benchmark_return_pct=None if curve is None else curve.benchmark_return_pct,
                excess_return_pct=None if curve is None else curve.excess_return_pct,
                max_drawdown_pct=None if curve is None else curve.max_drawdown_pct,
                benchmark_max_drawdown_pct=(
                    None if curve is None else curve.benchmark_max_drawdown_pct
                ),
                period_win_share=None if curve is None else curve.period_win_share,
                start_excess_pct=() if curve is None else tuple(curve.start_excess_pct),
                excess_early_pct=None if held is None else held.excess_early_pct,
                excess_late_pct=None if held is None else held.excess_late_pct,
                cost_paid_pct=None if curve is None else curve.cost_paid_pct,
                tried_before=tried_before,
                history_dates=len(days),
                history_from=limits[0].first_day.isoformat() if limits else None,
                history_metrics=tuple(item.label for item in limits),
            )
        )
        return result, verdict


def _label(key: str) -> str:
    """The metric's display name (the key itself when it is not in the catalogue)."""
    return next((entry.label for entry in lab_catalogue() if entry.key == key), key)


def verdict_out(verdict: Verdict) -> StrategyVerdict:
    return StrategyVerdict(
        level=verdict.level,  # type: ignore[arg-type]
        headline=verdict.headline,
        checks=[VerdictCheck(code=c.code, ok=c.ok, text=c.text) for c in verdict.checks],
        caveats=list(verdict.caveats),
    )


# ------------------------------------------------------------------ the service


def _taipei_day_start(now: datetime) -> datetime:
    local = now.astimezone(TAIPEI)
    return datetime.combine(local.date(), clock_time.min, TAIPEI)


class StrategyLab:
    """Meta, proposals, manual submissions and the user's runs."""

    def __init__(
        self,
        repository: Any,
        *,
        client: LLMClient | None = None,
        llm_enabled: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository: StrategyLabRepository = repository
        self.client = client
        self.llm_enabled = llm_enabled
        self._clock = clock or (lambda: datetime.now(UTC))

    # --------------------------------------------------------------- meta

    async def meta(self) -> LabMeta:
        state = await panel_state(self.repository)
        report = state.report
        history = await panel_history(self.repository, state)
        return LabMeta(
            llm_enabled=self.llm_enabled,
            panel=LabPanel(
                available=state.available,
                version=VERSION,
                as_of=None if report is None else report.as_of,
                first_day=None if report is None else report.params.first_day,
                sample_dates=0 if report is None else report.params.sample_dates,
            ),
            metrics=[
                LabMetric(
                    key=e.key,
                    label=e.label,
                    group=e.group,
                    unit=e.unit,
                    kind=e.kind,  # type: ignore[arg-type]
                    description=e.description,
                    history_from=None if history is None else history.start.get(e.key),
                    history_dates=None if history is None else history.dates(e.key),
                )
                for e in lab_catalogue()
            ],
            hold_choices=list(HOLD_CHOICES),
            min_history_dates={str(hold): hold_minimum(hold) for hold in HOLD_CHOICES},
            top_min=MIN_TOP,
            top_max=MAX_TOP,
            max_filters=MAX_FILTERS,
            max_goal=MAX_GOAL,
            notes=list(LAB_NOTES),
        )

    # --------------------------------------------------------------- creating runs

    async def check_can_propose(self, user_id: UUID) -> None:
        """Everything that must hold before the model is called (and a quota slot is used)."""
        if not self.llm_enabled:
            raise LabNotConfigured("AI 策略功能尚未設定，目前無法使用")
        await self._require_panel()
        await self._check_limits(user_id)

    async def _require_panel(self) -> PanelState:
        state = await panel_state(self.repository)
        if not state.available:
            raise LabUnavailable(
                "歷史資料還在準備中：選股的『因子成效』研究要先跑完一次，之後才能測試策略，請稍後再試"
            )
        return state

    async def _check_limits(self, user_id: UUID) -> None:
        if await self.repository.count_active_strategy_runs(user_id) >= MAX_ACTIVE_RUNS:
            raise LabLimit(
                f"你已經有 {MAX_ACTIVE_RUNS} 個策略在排隊或回測中，請等它們跑完再送出新的"
            )
        since = _taipei_day_start(self._clock())
        if await self.repository.count_strategy_runs_since(user_id, since) >= MAX_RUNS_PER_DAY:
            raise LabLimit(f"今天已經送出 {MAX_RUNS_PER_DAY} 個策略，請明天再試")

    async def propose(self, user_id: UUID, goal: str) -> StrategyRun:
        try:
            goal = clean_goal(goal)
        except ValueError as exc:
            raise LabInvalid([str(exc)]) from exc
        await self.check_can_propose(user_id)
        if self.client is None:
            raise LabNotConfigured("AI 策略功能尚未設定，目前無法使用")
        history = await panel_history(self.repository, await panel_state(self.repository))
        catalogue = lab_catalogue()
        context = _prompt_history(history)
        raw = storable(
            await self.client.complete_json(
                SYSTEM_PROMPT, build_payload(goal, catalogue, **context)
            )
        )
        attempts = 1
        spec, errors = _checked(raw, history)
        if spec is None:
            raw = storable(
                await self.client.complete_json(
                    SYSTEM_PROMPT,
                    build_payload(goal, catalogue, previous=raw, errors=errors, **context),
                )
            )
            attempts = 2
            spec, errors = _checked(raw, history)
        proposal = raw if isinstance(raw, dict) else None
        model = self.client.model_name
        if spec is None:
            run = StrategyRunRecord(
                id=uuid.uuid4(),
                user_id=user_id,
                created_at=self._clock(),
                status="rejected",
                source="ai",
                goal=goal,
                model=model,
                attempts=attempts,
                proposal=proposal,
                errors=errors,
            )
            await self.repository.create_strategy_run(run)
            return self._to_run(run)
        return await self._queue(
            user_id, spec, source="ai", goal=goal, model=model, attempts=attempts, proposal=proposal
        )

    async def submit(self, user_id: UUID, raw_spec: object) -> StrategyRun:
        history = await panel_history(self.repository, await panel_state(self.repository))
        spec, errors = _checked(storable(raw_spec), history)
        if spec is None:
            raise LabInvalid(errors)
        return await self._queue(
            user_id, spec, source="manual", goal="", model=None, attempts=0, proposal=None
        )

    async def _queue(
        self,
        user_id: UUID,
        spec: StrategySpec,
        *,
        source: str,
        goal: str,
        model: str | None,
        attempts: int,
        proposal: dict[str, Any] | None,
    ) -> StrategyRun:
        state = await self._require_panel()
        fingerprint = spec.fingerprint()
        assert state.batch is not None
        same = await self.repository.find_done_strategy_run(user_id, fingerprint, state.batch)
        if same is not None:
            return self._to_run(same)
        await self._check_limits(user_id)
        run = StrategyRunRecord(
            id=uuid.uuid4(),
            user_id=user_id,
            created_at=self._clock(),
            status="queued",
            source=source,
            goal=goal,
            model=model,
            attempts=attempts,
            proposal=proposal,
            spec=spec.canonical(),
            fingerprint=fingerprint,
            tried_before=await self.repository.count_distinct_fingerprints(user_id),
        )
        await self.repository.create_strategy_run(run)
        return self._to_run(run)

    # --------------------------------------------------------------- reading runs

    async def get(self, user_id: UUID, run_id: UUID) -> StrategyRun:
        run = await self.repository.get_strategy_run(user_id, run_id)
        if run is None:
            raise LabNotFound("找不到這筆策略紀錄")
        return self._to_run(run)

    async def list(self, user_id: UUID, *, limit: int = 20, offset: int = 0) -> StrategyRunList:
        runs, total = await self.repository.list_strategy_runs(user_id, limit=limit, offset=offset)
        return StrategyRunList(items=[_summary(run) for run in runs], total=total)

    @staticmethod
    def _to_run(record: StrategyRunRecord) -> StrategyRun:
        spec = None
        if record.spec is not None:
            parsed, _errors = parse_spec(record.spec)
            spec = None if parsed is None else spec_out(parsed)
        return StrategyRun(
            id=record.id,
            user_id=record.user_id,
            created_at=record.created_at,
            status=record.status,  # type: ignore[arg-type]
            source=record.source,  # type: ignore[arg-type]
            goal=record.goal,
            model=record.model,
            attempts=record.attempts,
            proposal=record.proposal,
            errors=list(record.errors),
            spec=spec,
            result=None if record.result is None else StrategyResult.model_validate(record.result),
            verdict=(
                None if record.verdict is None else StrategyVerdict.model_validate(record.verdict)
            ),
            error=record.error,
            started_at=record.started_at,
            finished_at=record.finished_at,
            tried_before=record.tried_before,
        )


def _summary(record: StrategyRunRecord) -> StrategyRunSummary:
    curve = (record.result or {}).get("curve") or {}
    return StrategyRunSummary(
        id=record.id,
        created_at=record.created_at,
        status=record.status,  # type: ignore[arg-type]
        source=record.source,  # type: ignore[arg-type]
        goal=record.goal,
        name=(record.spec or {}).get("name"),
        level=(record.verdict or {}).get("level"),
        headline=(record.verdict or {}).get("headline"),
        excess_return_pct=curve.get("excess_return_pct"),
        total_return_pct=curve.get("total_return_pct"),
    )


# ------------------------------------------------------------------ the worker's part

FAILED_UNEXPECTED = "回測沒有完成（系統發生非預期的錯誤），請稍後重新送出"
FAILED_SPEC = "這個策略的條件已不適用目前的指標，請重新送出"


async def run_next_strategy(
    repository: Any,
    *,
    clock: Callable[[], datetime] | None = None,
    release: Callable[[], Awaitable[None]] | None = None,
    cache: MarketCache | None = None,
) -> bool:
    """Put stuck runs back, claim the oldest queued run and finish it; False when none."""
    now = clock or (lambda: datetime.now(UTC))
    requeued, failed = await repository.recover_stale_strategy_runs(
        started_before=now() - STALE_AFTER, now=now()
    )
    if requeued or failed:
        logger.warning("strategy runs stuck: %d put back in the queue, %d failed", requeued, failed)
    run = await repository.claim_strategy_run(now())
    if run is None:
        return False
    started = time.monotonic()
    status = "failed"
    try:
        spec, _errors = parse_spec(run.spec)
        if spec is None:
            await repository.fail_strategy_run(run.id, now=now(), error=FAILED_SPEC)
        else:
            outcome = await StrategyBacktest(repository, release=release, cache=cache).run(
                spec, tried_before=run.tried_before
            )
            await repository.finish_strategy_run(
                run.id,
                now=now(),
                panel_batch=outcome.batch,
                result=outcome.result.model_dump(mode="json"),
                verdict=verdict_out(outcome.verdict).model_dump(mode="json"),
            )
            status = "done"
    except PanelUnavailable as exc:
        await _fail(repository, run.id, str(exc), now)
    except Exception:
        logger.exception("strategy run %s failed", run.id)
        await _fail(repository, run.id, FAILED_UNEXPECTED, now)
    logger.info("strategy run %s %s in %.1fs", run.id, status, time.monotonic() - started)
    return True


async def _fail(repository: Any, run_id: UUID, message: str, clock: Callable[[], datetime]) -> None:
    try:
        await repository.session.rollback()
    except AttributeError:
        pass  # the in-memory repository has no session
    await repository.fail_strategy_run(run_id, now=clock(), error=message)
