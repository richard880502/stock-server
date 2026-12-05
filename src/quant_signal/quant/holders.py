"""Pure helpers for the weekly TDCC concentration series."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from quant_signal.domain.models import ShareholdingPair, ShareholdingSnapshot

COMPARISON_GAP = timedelta(days=28)
# How far behind the newest week a screener read looks for the comparison row.
PAIR_WINDOW = timedelta(weeks=14)


def pair_snapshots(rows: list[ShareholdingSnapshot]) -> ShareholdingPair | None:
    """Newest row plus the newest row at least four weeks older (else the previous week).

    ``rows`` are one symbol's rows in any order; None when there are none.
    """
    if not rows:
        return None
    ordered = sorted(rows, key=lambda row: row.data_date, reverse=True)
    latest, older = ordered[0], ordered[1:]
    if not older:
        return ShareholdingPair(latest=latest)
    cutoff = latest.data_date - COMPARISON_GAP
    prior = next((row for row in older if row.data_date <= cutoff), older[0])
    return ShareholdingPair(latest=latest, prior=prior)


@dataclass(frozen=True)
class ConcentrationTrend:
    """Week-over-week movement of large-holder share and small-holder count."""

    weeks: int
    first_date: date
    last_date: date
    big_pct_change: float
    whale_pct_change: float
    retail_holders_change_pct: float | None
    concentrating_streak: int
    dispersing_streak: int
    big_up_weeks: int
    steps: int


def concentration_trend(
    rows: Sequence[ShareholdingSnapshot],
    *,
    max_weeks: int = 12,
    max_gap_days: int = 21,
) -> ConcentrationTrend | None:
    """Summarise one symbol's weekly concentration series.

    ``rows`` may be in any order and may repeat a ``data_date``; a repeated date keeps the
    row with the newest ``available_at``. Only the newest ``max_weeks`` weeks are read, and a
    gap of more than ``max_gap_days`` days between two consecutive weeks cuts the series, so
    only the newest unbroken run is used. None when that run holds fewer than two snapshots.

    ``concentrating_streak`` counts the newest consecutive steps where the large-holder share
    rose while small holders fell; ``dispersing_streak`` is the mirror image. A step with an
    unchanged large-holder share ends both streaks.
    """
    newest_by_date: dict[date, ShareholdingSnapshot] = {}
    for row in rows:
        current = newest_by_date.get(row.data_date)
        if current is None or row.available_at > current.available_at:
            newest_by_date[row.data_date] = row
    ordered = sorted(newest_by_date.values(), key=lambda row: row.data_date)
    window = ordered[-max_weeks:] if max_weeks > 0 else []

    runs: list[list[ShareholdingSnapshot]] = []
    run: list[ShareholdingSnapshot] = []
    for row in window:
        if run and (row.data_date - run[-1].data_date).days > max_gap_days:
            runs.append(run)
            run = [row]
        else:
            run.append(row)
    if run:
        runs.append(run)
    if not runs:
        return None
    series = runs[-1]
    if len(series) < 2:
        return None

    first, last = series[0], series[-1]
    big_up_weeks = 0
    concentrating_streak = 0
    dispersing_streak = 0
    for index in range(1, len(series)):
        prior, current = series[index - 1], series[index]
        big_delta = current.pct_ge400 - prior.pct_ge400
        retail_delta = current.retail_holders - prior.retail_holders
        if big_delta > 0:
            big_up_weeks += 1
        if big_delta > 0 and retail_delta < 0:
            concentrating_streak += 1
            dispersing_streak = 0
        elif big_delta < 0 and retail_delta > 0:
            dispersing_streak += 1
            concentrating_streak = 0
        else:
            concentrating_streak = 0
            dispersing_streak = 0

    retail_change: float | None = None
    if first.retail_holders:
        retail_change = (last.retail_holders - first.retail_holders) / first.retail_holders * 100

    return ConcentrationTrend(
        weeks=len(series),
        first_date=first.data_date,
        last_date=last.data_date,
        big_pct_change=round(last.pct_ge400 - first.pct_ge400, 4),
        whale_pct_change=round(last.pct_ge1000 - first.pct_ge1000, 4),
        retail_holders_change_pct=retail_change,
        concentrating_streak=concentrating_streak,
        dispersing_streak=dispersing_streak,
        big_up_weeks=big_up_weeks,
        steps=len(series) - 1,
    )
