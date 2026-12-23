"""Monthly revenue trend: rolling YoY, highs, growth streak and surprise. Pure arithmetic."""

from __future__ import annotations

import math
import statistics

from quant_signal.domain.fundamentals import MonthRevenuePoint, RevenueTrend
from quant_signal.domain.models import MonthlyRevenue
from quant_signal.quant.revenue import _ordinal, latest_by_period, revenue_metrics

MAX_MONTHS = 36

# Surprise: the latest month's log year-on-year ratio against the company's own past year.
SURPRISE_WINDOW = 12  # months before the latest that form the baseline
SURPRISE_MIN_MONTHS = 8
SURPRISE_CLIP = (0.05, 20.0)  # bounds of one month's revenue / year-earlier revenue
_FLAT_STD = 1e-9  # equal ratios leave only floating-point noise
HIGH_MIN_MONTHS = 11  # of the 12 months before the latest


def _growth(current: float, base: float) -> float | None:
    return round((current / base - 1) * 100, 2) if base > 0 else None


def _rolling_yoy(by_month: dict[int, MonthlyRevenue], position: int, span: int) -> float | None:
    """Sum of the last ``span`` months vs the same months a year earlier (all must exist)."""
    now = [by_month.get(position - offset) for offset in range(span)]
    before = [by_month.get(position - offset - 12) for offset in range(span)]
    if any(row is None for row in now) or any(row is None for row in before):
        return None
    return _growth(
        sum(row.revenue for row in now if row), sum(row.revenue for row in before if row)
    )


def _log_yoy(by_month: dict[int, MonthlyRevenue], position: int) -> float | None:
    now, before = by_month.get(position), by_month.get(position - 12)
    if now is None or before is None or now.revenue <= 0 or before.revenue <= 0:
        return None
    low, high = SURPRISE_CLIP
    return math.log(min(max(now.revenue / before.revenue, low), high))


def _surprise(by_month: dict[int, MonthlyRevenue], position: int) -> float | None:
    """(latest log YoY - mean of the previous twelve) / their sample standard deviation."""
    latest = _log_yoy(by_month, position)
    past = [
        value
        for offset in range(1, SURPRISE_WINDOW + 1)
        if (value := _log_yoy(by_month, position - offset)) is not None
    ]
    if latest is None or len(past) < SURPRISE_MIN_MONTHS:
        return None
    spread = statistics.stdev(past)
    if spread <= _FLAT_STD:
        return None
    return round((latest - statistics.fmean(past)) / spread, 4)


def _vs_prior_high(by_month: dict[int, MonthlyRevenue], position: int) -> float | None:
    """Latest revenue against the highest of the twelve months before it, in percent."""
    prior = [row.revenue for o in range(1, 13) if (row := by_month.get(position - o))]
    latest = by_month[position].revenue
    if len(prior) < HIGH_MIN_MONTHS or latest <= 0:
        return None
    return _growth(latest, max(prior))


def revenue_trend(
    rows: list[MonthlyRevenue], *, include_months: bool = True
) -> RevenueTrend | None:
    """Trend of one company from its (point-in-time visible) monthly rows, any order.

    Per-month ``yoy_pct`` / ``mom_pct`` are the published figures; a missing one is
    derived from the same/previous month when that row exists. ``yoy_3m_pct`` /
    ``yoy_12m_pct`` need all 3 / 12 months and their year-earlier twins. The streak counts
    consecutive months ending at the latest with YoY > 0; ``is_12m_high`` needs twelve
    consecutive months, ``is_history_high`` at least twelve months held in total.
    ``surprise`` uses up to 25 months (see ``_surprise``), ``vs_12m_high_pct`` the latest
    thirteen.
    """
    by_period = latest_by_period(rows)
    if not by_period:
        return None
    by_month = {_ordinal(period): row for period, row in by_period.items()}

    def yoy(row: MonthlyRevenue) -> float | None:
        if row.yoy_pct is not None:
            return row.yoy_pct
        prior = by_month.get(_ordinal(row.period) - 12)
        return _growth(row.revenue, prior.revenue) if prior else None

    def mom(row: MonthlyRevenue) -> float | None:
        if row.mom_pct is not None:
            return row.mom_pct
        prior = by_month.get(_ordinal(row.period) - 1)
        return _growth(row.revenue, prior.revenue) if prior else None

    filled = [row.model_copy(update={"yoy_pct": yoy(row)}) for row in by_period.values()]
    base = revenue_metrics(filled)
    assert base is not None  # rows is non-empty
    latest_period = max(by_period)
    position = _ordinal(latest_period)
    history_high: bool | None = None
    if len(by_period) >= 12:
        history_high = by_period[latest_period].revenue >= max(
            r.revenue for r in by_period.values()
        )
    months = [
        MonthRevenuePoint(
            period=row.period, revenue=row.revenue, yoy_pct=yoy(row), mom_pct=mom(row)
        )
        for row in sorted(by_period.values(), key=lambda item: item.period)[-MAX_MONTHS:]
    ]
    return RevenueTrend(
        symbol=by_period[latest_period].symbol,
        latest_period=latest_period,
        months=months if include_months else [],
        yoy_3m_pct=_rolling_yoy(by_month, position, 3),
        yoy_12m_pct=_rolling_yoy(by_month, position, 12),
        is_12m_high=base.is_12m_high,
        is_history_high=history_high,
        history_months=len(by_period),
        growth_streak_months=base.consecutive_positive_yoy,
        surprise=_surprise(by_month, position),
        vs_12m_high_pct=_vs_prior_high(by_month, position),
    )
