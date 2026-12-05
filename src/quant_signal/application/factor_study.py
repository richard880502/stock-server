"""The screener factor study: measure every metric, score and preset against what followed.

Run by the sync worker only (it reads the whole stored history, which takes a while); the API
only reads the stored report. For each sample date it rebuilds the snapshot as it looked then
(``ScreenerSnapshotService.build`` reads nothing published after that day), measures the
forward returns of the stocks over the next 5 / 20 / 60 sessions and summarizes them. Nothing
here changes a score or a preset: it is a record of the past, not a prediction.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from statistics import median
from typing import Protocol

import numpy as np
from pydantic import BaseModel

from quant_signal.application.factor_study_ports import FactorStudyRepository
from quant_signal.application.ports import QuantRepository
from quant_signal.application.screener import (
    PRESETS,
    ScreenerSnapshotService,
    SnapshotRow,
    market_day_complete,
    select_rows,
    snapshot_value,
)
from quant_signal.domain.factor_study import (
    FactorStudyReport,
    MetricRecord,
    SelectionRecord,
    StudyParams,
)
from quant_signal.quant import factor_study as maths
from quant_signal.quant.screener import METRICS, SCORE_KEYS, VERSION, daily_returns

logger = logging.getLogger(__name__)

TOP_N = 20  # the list size measured for every preset
KEEP_REPORTS = 8
ALL_SESSIONS = 1_000_000  # "every stored session" for the calendar and history reads


# Fixed caveats shown next to every report (API ``notes``, the screener page).
STUDY_NOTES = [
    "過去表現是用歷史資料回算的結果，不代表未來，也不是投資建議。",
    "超額報酬是相對同一天全體流動股票（20 日均成交值 2,000 萬元以上）平均報酬的差距；"
    "大盤下跌時，超額為正仍可能是虧損。",
    "買進以訊號隔一個交易日的收盤價計算；只有『不重疊期間』的數字扣除了一次來回約 0.585% 的"
    "手續費與證交稅，未計滑價。",
    "樣本只有約一年半，且期間以多頭為主，數字會隨資料累積而改變。",
]


class StudyRepository(QuantRepository, FactorStudyRepository, Protocol):
    """What the study needs: the market reads plus the report store."""


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


async def study_due(repository: StudyRepository) -> bool:
    """No report for the current screener version yet, or at least ``STEP`` complete sessions
    have passed since the newest report's ``as_of``."""
    latest = await repository.latest_factor_study(VERSION)
    if latest is None:
        return True
    calendar = await repository.market_session_calendar(date.max, maths.STEP * 4)
    newer = {
        item.trading_date
        for items in calendar.values()
        for item in items
        if item.trading_date > latest.as_of and market_day_complete(calendar, item.trading_date)
    }
    return len(newer) >= maths.STEP


class ScreenerStudyResponse(BaseModel):
    report: FactorStudyReport | None
    notes: list[str]


async def latest_study(repository: FactorStudyRepository) -> ScreenerStudyResponse:
    """The stored report for the current screener version (older versions are never served)."""
    return ScreenerStudyResponse(
        report=await repository.latest_factor_study(VERSION), notes=STUDY_NOTES
    )


class FactorStudyService:
    def __init__(
        self,
        repository: StudyRepository,
        screener: ScreenerSnapshotService,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.screener = screener
        self._clock = clock or (lambda: datetime.now(UTC))

    async def complete_sessions(self) -> list[date]:
        """Every stored session both markets published completely, oldest first.

        TW and TWO each report their own rows; ``market_day_complete`` needs both, so a
        session in this list exists for every stock whatever its market.
        """
        calendar = await self.repository.market_session_calendar(date.max, ALL_SESSIONS)
        days = sorted({item.trading_date for items in calendar.values() for item in items})
        return [day for day in days if market_day_complete(calendar, day)]

    async def forward_returns(
        self, sessions: list[date], entries: list[int]
    ) -> dict[str, np.ndarray]:
        """Per symbol an array ``[sample date, horizon]`` of forward returns (nan = unknown).

        One streaming pass over the history; only the finished arrays are kept. The daily
        returns of a stock are aligned to ``sessions`` (nan where it has no row), and a
        holding of sample date *d* starts at the close of ``d + LAG`` and earns the returns of
        the sessions after it, never the entry session's own or the snapshot day's.
        """
        position = {day: index for index, day in enumerate(sessions)}
        result: dict[str, np.ndarray] = {}
        async for symbol, _name, _market, rows in self.repository.iter_market_histories(
            sessions[-1], ALL_SESSIONS
        ):
            close = np.array([np.nan if row[1] is None else row[1] for row in rows], dtype=float)
            change = np.array([np.nan if row[2] is None else row[2] for row in rows], dtype=float)
            daily = daily_returns(close, change)
            aligned = np.full(len(sessions), np.nan)
            for row, value in zip(rows, daily, strict=True):
                index = position.get(row[0])
                if index is not None:
                    aligned[index] = value
            table = np.full((len(entries), len(maths.HORIZONS)), np.nan)
            for s, entry in enumerate(entries):
                for h, horizon in enumerate(maths.HORIZONS):
                    value = maths.forward_return(aligned, entry, horizon)
                    if value is not None:
                        table[s, h] = value
            result[symbol] = table
        return result

    async def run(self) -> FactorStudyReport | None:
        started = time.monotonic()
        sessions = await self.complete_sessions()
        indexes = maths.sample_indexes(len(sessions))
        if len(indexes) < maths.MIN_DATES:
            logger.info(
                "factor study: %d sample dates (need %d), nothing computed",
                len(indexes),
                maths.MIN_DATES,
            )
            return None
        entries = [index + maths.LAG for index in indexes]
        forwards = await self.forward_returns(sessions, entries)

        horizons = maths.HORIZONS
        score_keys = ["composite", *SCORE_KEYS]
        metric_keys = [metric.key for metric in METRICS if metric.kind == "number"]
        acc = _Accumulator(score_keys, metric_keys)
        used: list[date] = []
        for sample, index in enumerate(indexes):
            day = sessions[index]
            rows = await self.screener.build(day)  # one date at a time, then dropped
            if not rows:
                continue
            used.append(day)
            acc.add_day(day, rows, sample, forwards)
            await asyncio.sleep(0)

        if len(used) < maths.MIN_DATES:
            logger.info("factor study: only %d sample dates had a snapshot", len(used))
            return None
        split_day = used[maths.split_index(len(used))]

        metrics: list[MetricRecord] = []
        for key in [*score_keys, *metric_keys]:
            kind = "score" if key in score_keys else "metric"
            for horizon in horizons:
                summary = maths.summarize_metric(
                    key, horizon, acc.metric_days.get((key, horizon), []), split_day=split_day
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
                )
                if selection is not None:
                    presets.append(SelectionRecord(**selection.__dict__))

        report = FactorStudyReport(
            id=uuid.uuid4(),
            version=VERSION,
            as_of=used[-1],
            computed_at=self._clock(),
            params=StudyParams(
                step=maths.STEP,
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
        )
        await self.repository.save_factor_study(report)
        await self.repository.prune_factor_studies(VERSION, KEEP_REPORTS)
        logger.info(
            "factor study: %d sample dates, %d metric records, %d preset records in %.1fs",
            len(used),
            len(metrics),
            len(presets),
            time.monotonic() - started,
        )
        return report


class _Accumulator:
    """The per-date results of one run; ``add_day`` keeps only numbers, never the rows."""

    def __init__(self, score_keys: list[str], metric_keys: list[str]) -> None:
        self.keys = [*score_keys, *metric_keys]
        self.metric_days: dict[tuple[str, int], list[maths.MetricDay]] = {}
        self.pick_days: dict[tuple[str, int], list[maths.PickDay]] = {}
        self.universe_means: dict[int, list[float]] = {h: [] for h in maths.HORIZONS}
        self.universe_sizes: list[int] = []  # at the 20-session horizon
        self._score_keys = set(score_keys)

    def add_day(
        self,
        day: date,
        rows: list[SnapshotRow],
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
        lists = {
            preset["key"]: select_rows(
                rows,
                filters=preset["filters"],
                sort=preset["sort"],
                order=preset["order"],
                exclude_risk=preset["exclude_risk"],
                accept=lambda row, sort=preset["sort"]: (
                    _finite_number(snapshot_value(row, sort)) is not None
                ),
                limit=TOP_N,
            )
            for preset in PRESETS
        }
        columns = {key: self._column(key, universe) for key in self.keys}
        for h, horizon in enumerate(maths.HORIZONS):
            known = [None if math.isnan(value) else float(value) for value in grid[:, h]]
            universe_fw = [known[i] for i in member]
            present = [value for value in universe_fw if value is not None]
            if present:
                self.universe_means[horizon].append(float(np.mean(present)))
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

    def _column(self, key: str, universe: list[SnapshotRow]) -> list[float | None]:
        if key == "composite":
            return [row.composite for row in universe]
        if key in self._score_keys:
            return [row.scores.get(key) for row in universe]
        return [_finite_number(row.metrics.get(key)) for row in universe]


def _in_universe(row: SnapshotRow) -> bool:
    """Liquid enough and free of risk flags: the stocks every excess return is measured against."""
    turnover = _finite_number(row.metrics.get("avg_turnover_20d"))
    return turnover is not None and turnover >= maths.MIN_TURNOVER and not row.flags
