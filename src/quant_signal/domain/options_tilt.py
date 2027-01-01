"""外資選擇權傾向: foreign investors' TXO option tilt against its own past year. Pure: no I/O.

``net`` is (call net open-interest value) - (put net open-interest value) in thousands of
NT$; ``z`` measures it against the trailing ``WINDOW`` sessions, the day itself included
(sample standard deviation). Bullish when ``z > 0``. It is shown and tracked only: no
existing rule uses it.

The figures of day t are published after its close, so the rule that follows it trades at
the close of session t+1: the position over close[d-1] -> close[d] is the state of day d-2.
Percentages are percent (5.0 = 5%).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from math import sqrt
from typing import Literal

from pydantic import BaseModel

from quant_signal.domain.market_timing import TimingPerformance

WINDOW = 250
COST_PCT = 0.1  # of equity, on every switch
SESSIONS_PER_YEAR = 250
SERIES_SESSIONS = 250
# The first session after this indicator went on the site: from here on it is out of sample.
TRACKING_START = date(2027, 1, 4)
MAX_GAP = timedelta(days=20)  # like ``market_position.MAX_GAP``: longer is a hole

TiltState = Literal["bullish", "bearish"]


class TiltLatest(BaseModel):
    net_value_ntd_k: int
    call_net_value_ntd_k: int
    put_net_value_ntd_k: int
    z: float | None


class TiltComparison(BaseModel):
    """The rule against holding throughout: price index only, no dividends."""

    start: date
    end: date
    rule: TimingPerformance
    buy_and_hold: TimingPerformance


class TiltTracking(BaseModel):
    start: date
    sessions: int
    rule_return_pct: float
    buy_and_hold_return_pct: float
    in_market_pct: float


class TiltPoint(BaseModel):
    date: date
    z: float
    index_close: float | None


class OptionsTilt(BaseModel):
    as_of: date | None  # latest day with option data
    window: int
    cost_pct: float
    ready: bool  # a z exists for ``as_of``
    sessions: int
    sessions_needed: int
    history_start: date | None
    latest: TiltLatest | None
    state: TiltState | None
    since: date | None  # first day of the current unbroken state
    sessions_in_state: int | None
    switches_past_year: int | None
    index_close: float | None  # on ``as_of``
    comparison: TiltComparison | None
    tracking: TiltTracking | None
    series: list[TiltPoint]


def z_scores(values: Sequence[float], window: int = WINDOW) -> list[float | None]:
    """``None`` before ``window`` values exist and where they are all the same.

    Running sums, so the whole history costs one pass; the inputs are whole thousands of
    NTD, for which the sums are exact."""
    out: list[float | None] = [None] * len(values)
    if window < 2:
        return out
    total = squares = 0
    for index, value in enumerate(values):
        total += value
        squares += value * value
        if index >= window:
            old = values[index - window]
            total -= old
            squares -= old * old
        if index >= window - 1:
            spread_sq = window * squares - total * total  # variance x window x (window - 1)
            if spread_sq > 1e-12 * max(1.0, window * squares):
                spread = sqrt(spread_sq / (window * (window - 1)))
                out[index] = (value - total / window) / spread
    return out


def _state(z: float | None) -> TiltState | None:
    if z is None:
        return None
    return "bullish" if z > 0 else "bearish"


@dataclass(frozen=True)
class _Step:
    """One session on which the rule has a position."""

    date: date
    growth: float  # index close over the previous session's close
    invested: bool
    switched: bool


def _steps(joined: Sequence[tuple[date, float, TiltState | None]]) -> list[_Step]:
    """``joined`` is ``(date, index close, state published before that session)``, oldest
    first. The position over close[i-1] -> close[i] was taken at close[i-1], with what was
    known before that session."""
    steps: list[_Step] = []
    held: bool | None = None
    for index in range(1, len(joined)):
        signal = joined[index - 1][2]
        if signal is None:
            continue  # a flat window: the position is left as it was
        invested = signal == "bullish"
        steps.append(
            _Step(
                date=joined[index][0],
                growth=joined[index][1] / joined[index - 1][1],
                invested=invested,
                switched=held is not None and invested != held,
            )
        )
        held = invested
    return steps


def _curves(steps: Sequence[_Step]) -> tuple[list[float], list[float]]:
    """Equity of the rule and of buy-and-hold, both starting at 1."""
    rule, passive = [1.0], [1.0]
    for step in steps:
        value = rule[-1] * (step.growth if step.invested else 1.0)
        if step.switched:
            value *= 1 - COST_PCT / 100
        rule.append(value)
        passive.append(passive[-1] * step.growth)
    return rule, passive


def _drawdown_pct(equity: Sequence[float]) -> float:
    peak, worst = equity[0], 0.0
    for value in equity:
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return round(worst * 100, 2)


def _performance(equity: Sequence[float], in_market_pct: float) -> TimingPerformance:
    sessions = len(equity) - 1
    return TimingPerformance(
        annualized_pct=round((equity[-1] ** (SESSIONS_PER_YEAR / sessions) - 1) * 100, 2),
        max_drawdown_pct=_drawdown_pct(equity),
        in_market_pct=in_market_pct,
    )


def _invested_pct(steps: Sequence[_Step]) -> float:
    return round(sum(step.invested for step in steps) / len(steps) * 100, 1)


def _comparison(steps: Sequence[_Step]) -> TiltComparison | None:
    if not steps:
        return None
    rule, passive = _curves(steps)
    return TiltComparison(
        start=steps[0].date,
        end=steps[-1].date,
        rule=_performance(rule, _invested_pct(steps)),
        buy_and_hold=_performance(passive, 100.0),
    )


def _tracking(steps: Sequence[_Step], start: date) -> TiltTracking | None:
    counted = [step for step in steps if step.date >= start]
    if not counted:
        return None
    rule, passive = _curves(counted)
    return TiltTracking(
        start=counted[0].date,
        sessions=len(counted),
        rule_return_pct=round((rule[-1] - 1) * 100, 2),
        buy_and_hold_return_pct=round((passive[-1] - 1) * 100, 2),
        in_market_pct=_invested_pct(counted),
    )


def _latest_run(positions: Sequence[tuple[date, int, int]]) -> Sequence[tuple[date, int, int]]:
    """The newest stretch of days without a hole longer than ``MAX_GAP``: a missing stretch
    of history must not be bridged as if the days on either side were neighbours."""
    start = 0
    for index in range(1, len(positions)):
        if positions[index][0] - positions[index - 1][0] > MAX_GAP:
            start = index
    return positions[start:]


def _sessions(
    positions: Sequence[tuple[date, int, int]],
    states: Sequence[TiltState | None],
    closes: Mapping[date, float],
) -> list[tuple[date, float, TiltState | None]]:
    """``(date, index close, state published before that session)`` for every index session
    from the first option day on: the newest reading of an earlier day. Counting this way
    keeps the lag at one session to act, also across a day that lacks one of the two
    figures."""
    if not positions:
        return []
    out: list[tuple[date, float, TiltState | None]] = []
    known: TiltState | None = None
    cursor = 0
    for on in sorted(day for day in closes if day >= positions[0][0]):
        while cursor < len(positions) and positions[cursor][0] < on:
            if states[cursor] is not None:
                known = states[cursor]
            cursor += 1
        out.append((on, closes[on], known))
    return out


def options_tilt(
    positions: Sequence[tuple[date, int, int]],
    closes: Mapping[date, float],
    *,
    window: int = WINDOW,
    tracking_start: date = TRACKING_START,
) -> OptionsTilt:
    """``positions`` are ``(date, call net, put net)`` oldest first; ``closes`` the index
    closes by date."""
    positions = _latest_run(positions)
    nets = [call - put for _, call, put in positions]
    scores = z_scores(nets, window)
    states = [_state(z) for z in scores]
    result = OptionsTilt(
        as_of=None,
        window=window,
        cost_pct=COST_PCT,
        ready=False,
        sessions=len(positions),
        sessions_needed=max(window - len(positions), 0),
        history_start=None,
        latest=None,
        state=None,
        since=None,
        sessions_in_state=None,
        switches_past_year=None,
        index_close=None,
        comparison=None,
        tracking=None,
        series=[],
    )
    if not positions:
        return result
    day, call, put = positions[-1]
    result.as_of, result.history_start = day, positions[0][0]
    result.index_close = closes.get(day)
    z = scores[-1]
    result.latest = TiltLatest(
        net_value_ntd_k=nets[-1],
        call_net_value_ntd_k=call,
        put_net_value_ntd_k=put,
        z=None if z is None else round(z, 4),
    )
    result.ready, result.state = z is not None, states[-1]
    if result.state is not None:
        first = len(states) - 1
        while first > 0 and states[first - 1] == result.state:
            first -= 1
        result.since = positions[first][0]
        result.sessions_in_state = len(states) - first
        known = [state for state in states if state is not None][-(SESSIONS_PER_YEAR + 1) :]
        result.switches_past_year = sum(a != b for a, b in zip(known, known[1:], strict=False))

    joined = _sessions(positions, states, closes)
    steps = _steps(joined)
    result.comparison = _comparison(steps)
    result.tracking = _tracking(steps, tracking_start)
    result.series = [
        TiltPoint(date=on, z=round(score, 4), index_close=closes.get(on))
        for (on, _, _), score in zip(positions, scores, strict=True)
        if score is not None
    ][-SERIES_SESSIONS:]
    return result
