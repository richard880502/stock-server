""""Just holding the market" next to the factor study: per sample date, what a market-cap
weighted basket and the 0050 ETF earned over the same forward horizons as the stocks."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date

import numpy as np

from quant_signal.domain.factor_study import BenchmarkDay, BenchmarkRecord
from quant_signal.quant import factor_study as maths
from quant_signal.quant.strategy_panel import PanelRow

ETF_SYMBOL = "0050.TW"
# The share of a date's stocks that need a market value for the weighted basket to stand for
# the market (share counts are only known from when their history was collected).
MIN_CAP_COVERAGE = 0.9


def cap_weighted(rows: Sequence[PanelRow], forwards: np.ndarray) -> dict[str, float]:
    """Forward returns (%) of the date's stocks weighted by market value, per horizon.

    ``forwards`` is ``[row, horizon]`` in the order of ``rows``. Empty when too few stocks
    have a market value; a horizon nothing can be measured on is left out.
    """
    caps = np.array([_cap(row) for row in rows], dtype=float)
    valued = ~np.isnan(caps)
    if not rows or valued.sum() < MIN_CAP_COVERAGE * len(rows):
        return {}
    found: dict[str, float] = {}
    for h, horizon in enumerate(maths.HORIZONS):
        known = valued & ~np.isnan(forwards[:, h])
        if known.any():
            value = np.average(forwards[known, h], weights=caps[known])
            found[str(horizon)] = round(float(value) * 100, 4)
    return found


def _cap(row: PanelRow) -> float:
    value = row.metrics.get("market_cap")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return math.nan
    return float(value)


def etf_forwards(aligned: np.ndarray, entry: int) -> dict[str, float]:
    """Forward returns (%) of the ETF from the ``entry`` session. A horizon with any session
    missing from its stored history is left out: a gap must not count as a flat day."""
    found: dict[str, float] = {}
    for horizon in maths.HORIZONS:
        window = aligned[entry : entry + horizon + 1]
        if len(window) != horizon + 1 or not np.isfinite(window).all():
            continue
        value = maths.forward_return(aligned, entry, horizon)
        if value is not None:
            found[str(horizon)] = round(value * 100, 4)
    return found


def benchmark_records(
    days: Sequence[BenchmarkDay], universe: dict[tuple[date, int], float]
) -> list[BenchmarkRecord]:
    """Each benchmark's mean over the dates it is known on, next to the mean of the liquid
    universe (``universe[(day, horizon)]``, a fraction) on those same dates."""
    records: list[BenchmarkRecord] = []
    for key, pick in (("cap_weighted", "cap_weighted_pct"), ("etf_0050", "etf_0050_pct")):
        for horizon in maths.HORIZONS:
            both = [
                (getattr(item, pick)[str(horizon)], universe[(item.day, horizon)])
                for item in days
                if str(horizon) in getattr(item, pick) and (item.day, horizon) in universe
            ]
            if not both:
                continue
            records.append(
                BenchmarkRecord(
                    key=key,
                    horizon=horizon,
                    dates=len(both),
                    return_pct=round(float(np.mean([a for a, _ in both])), 4),
                    universe_return_pct=round(float(np.mean([b for _, b in both])) * 100, 4),
                )
            )
    return records
