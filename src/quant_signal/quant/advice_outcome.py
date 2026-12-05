"""Measure what a stock did after a piece of AI advice.

Pure arithmetic on prices the caller already holds: no I/O, no database, no async. The caller
supplies the entry session (the last session at or before the advice date), the sessions the
stock actually traded afterwards and the index closes over the same dates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from quant_signal.domain.advice import AdviceOutcome, FirstHit

__all__ = ["DayPrice", "evaluate_outcome"]


@dataclass(frozen=True)
class DayPrice:
    """One session of a stock: the high, the low and the close that were printed."""

    day: date
    high: float
    low: float
    close: float


def evaluate_outcome(
    *,
    advice_id: UUID,
    horizon: int,
    direction: int | None,
    stop_loss: float | None,
    take_profit: float | None,
    entry: DayPrice,
    window: Sequence[DayPrice],
    market_sessions: int,
    benchmark_entry: float | None,
    benchmark_closes: Mapping[date, float],
    cash_dividends: float = 0.0,
    corporate_action: bool = False,
    now: datetime,
) -> AdviceOutcome | None:
    """Measure the ``horizon`` sessions after ``entry``.

    ``direction`` is the advice's side (+1 long, -1 short, 0 or None no side, see
    ``domain.advice.stance_direction``); the stop and the target are only read for a side.
    ``window`` holds the sessions strictly after ``entry`` in ascending order and may be any
    length: only its first ``horizon`` rows are measured. ``market_sessions`` counts the market
    sessions that passed since ``entry``, which is at least as many as the stock traded, so a
    suspended stock still reaches ``final``. Returns None when nothing was measured yet.
    """
    if entry.close <= 0:
        raise ValueError("entry close must be positive")
    if horizon <= 0:
        raise ValueError("horizon must be positive")

    rows = list(window)[:horizon]
    if not rows:
        return None

    last = rows[-1]
    return_pct = round(((last.close + cash_dividends) / entry.close - 1) * 100, 4)
    benchmark_return_pct = _benchmark_return(
        benchmark_entry, benchmark_closes, entry.day, last.day
    )
    excess_pct = (
        round(return_pct - benchmark_return_pct, 4)
        if benchmark_return_pct is not None
        else None
    )
    hit_stop, hit_target, first_hit, hit_date = _evaluate_levels(
        direction, stop_loss, take_profit, rows
    )

    return AdviceOutcome(
        advice_id=advice_id,
        horizon=horizon,
        final=market_sessions >= horizon,
        sessions=min(market_sessions, horizon),
        entry_date=entry.day,
        entry_close=entry.close,
        last_date=last.day,
        last_close=last.close,
        return_pct=return_pct,
        benchmark_return_pct=benchmark_return_pct,
        excess_pct=excess_pct,
        max_gain_pct=round((max(row.high for row in rows) / entry.close - 1) * 100, 4),
        max_drawdown_pct=round((min(row.low for row in rows) / entry.close - 1) * 100, 4),
        hit_stop=hit_stop,
        hit_target=hit_target,
        first_hit=first_hit,
        hit_date=hit_date,
        corporate_action=corporate_action,
        evaluated_at=now,
    )


def _benchmark_return(
    benchmark_entry: float | None,
    benchmark_closes: Mapping[date, float],
    entry_day: date,
    last_day: date,
) -> float | None:
    """The index return over the measured sessions, or None when it cannot be measured."""
    if benchmark_entry is None or benchmark_entry <= 0:
        return None
    candidates = [day for day in benchmark_closes if entry_day < day <= last_day]
    if not candidates:
        return None
    return round((benchmark_closes[max(candidates)] / benchmark_entry - 1) * 100, 4)


def _evaluate_levels(
    direction: int | None,
    stop_loss: float | None,
    take_profit: float | None,
    rows: Sequence[DayPrice],
) -> tuple[bool | None, bool | None, FirstHit | None, date | None]:
    """Whether the stop and the target were hit, and which of them came first."""
    if direction not in (1, -1):
        return None, None, None, None

    hit_stop: bool | None = None
    if stop_loss is not None:
        hit_stop = any(_stop_hit(row, direction, stop_loss) for row in rows)
    hit_target: bool | None = None
    if take_profit is not None:
        hit_target = any(_target_hit(row, direction, take_profit) for row in rows)

    first_hit: FirstHit | None = None
    hit_date: date | None = None
    for row in rows:
        stop_hit = stop_loss is not None and _stop_hit(row, direction, stop_loss)
        target_hit = take_profit is not None and _target_hit(row, direction, take_profit)
        if stop_hit and target_hit:
            first_hit, hit_date = "both", row.day
            break
        if stop_hit:
            first_hit, hit_date = "stop", row.day
            break
        if target_hit:
            first_hit, hit_date = "target", row.day
            break
    return hit_stop, hit_target, first_hit, hit_date


def _stop_hit(row: DayPrice, direction: int, stop_loss: float) -> bool:
    """A long is stopped out when the low trades through the stop, a short when the high does."""
    return row.low <= stop_loss if direction == 1 else row.high >= stop_loss


def _target_hit(row: DayPrice, direction: int, take_profit: float) -> bool:
    """A long reaches its target on the high, a short on the low."""
    return row.high >= take_profit if direction == 1 else row.low <= take_profit
