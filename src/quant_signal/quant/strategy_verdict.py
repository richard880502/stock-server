"""Turn the numbers of a strategy backtest into a fixed-rule verdict.

The module is pure: standard library only, no pydantic, no I/O. It never predicts and never
advises. Every sentence states a measured number and what it means, so the same numbers always
produce the same verdict. Comments and docstrings are in English; the sentences an investor reads
are in Traditional Chinese (Taiwan wording).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

__all__ = [
    "MAX_EXTRA_DRAWDOWN",
    "MIN_AVG_PICKS",
    "MIN_HISTORY_DATES",
    "MIN_PICK_DATE_SHARE",
    "MIN_PERIODS",
    "MIN_WIN_SHARE",
    "Check",
    "Verdict",
    "VerdictInput",
    "judge",
]

MIN_AVG_PICKS = 5.0
MIN_PICK_DATE_SHARE = 0.8
MIN_PERIODS = 6
MIN_HISTORY_DATES = 26  # weekly sample dates: about half a year
MIN_WIN_SHARE = 0.5
MAX_EXTRA_DRAWDOWN = 10.0

_HEADLINES = {
    "insufficient": "樣本不足，無法判斷這個策略",
    "fail": "過去這段期間沒有贏過全體平均",
    "weak": "過去有贏過全體平均，但有不穩定的地方",
    "pass": "過去這段期間穩定贏過全體平均",
}


@dataclass(frozen=True)
class VerdictInput:
    """The numbers one strategy backtest produced."""

    sample_dates: int
    dates_with_picks: int
    avg_picks: float
    periods: int | None
    total_return_pct: float | None
    benchmark_return_pct: float | None
    excess_return_pct: float | None
    max_drawdown_pct: float | None
    benchmark_max_drawdown_pct: float | None
    period_win_share: float | None
    start_excess_pct: tuple[float, ...]
    excess_early_pct: float | None
    excess_late_pct: float | None
    cost_paid_pct: float | None
    tried_before: int = 0
    # Set when a metric of the strategy starts later than the stored history: the sample dates
    # of the whole history, the day the test could start (ISO text) and those metrics' names.
    history_dates: int | None = None
    history_from: str | None = None
    history_metrics: tuple[str, ...] = ()


@dataclass(frozen=True)
class Check:
    """One fixed rule, its outcome and the sentence that reports it."""

    code: str
    ok: bool
    text: str


@dataclass(frozen=True)
class Verdict:
    """The whole verdict: a level, a headline, the checks and the caveats."""

    level: str
    headline: str
    checks: tuple[Check, ...]
    caveats: tuple[str, ...]


def judge(data: VerdictInput) -> Verdict:
    """Apply the fixed rules to one backtest and return the verdict."""
    checks: list[Check] = []

    picks = _check_picks(data)
    checks.append(picks)
    periods = _check_periods(data)
    checks.append(periods)
    history = _check_history(data)
    if history is not None:
        checks.append(history)
    if not picks.ok or not periods.ok:
        # Without enough picks or enough holding periods nothing else can be trusted.
        return Verdict(
            level="insufficient",
            headline=_HEADLINES["insufficient"],
            checks=tuple(checks),
            caveats=_caveats(data),
        )

    for check in (
        _check_beats_universe(data),
        _check_period_consistency(data),
        _check_both_halves(data),
        _check_start_robust(data),
        _check_drawdown(data),
    ):
        if check is not None:
            checks.append(check)

    level = _level(checks, _find(checks, "beats_universe"))
    return Verdict(
        level=level,
        headline=_HEADLINES[level],
        checks=tuple(checks),
        caveats=_caveats(data),
    )


def _check_picks(data: VerdictInput) -> Check:
    """Rule 1: the rules must list enough stocks on enough sample dates."""
    avg = _num(data.avg_picks)
    mean = 0.0 if avg is None else avg
    share = data.dates_with_picks / data.sample_dates if data.sample_dates > 0 else 0.0
    ok = mean >= MIN_AVG_PICKS and share >= MIN_PICK_DATE_SHARE
    if ok:
        text = (
            f"條件平均每次選出 {mean:.1f} 檔，{data.sample_dates} 個取樣日中有 "
            f"{data.dates_with_picks} 個選得出足夠的股票。"
        )
    else:
        text = (
            f"選出的股票太少：平均每次只選出 {mean:.1f} 檔，{data.sample_dates} 個取樣日中只有 "
            f"{data.dates_with_picks} 個選得出至少 {int(MIN_AVG_PICKS)} 檔，樣本不足以判斷"
            "（條件可能太嚴，或較早的日子還沒有這些資料）。"
        )
    return Check(code="enough_picks", ok=ok, text=text)


def _check_periods(data: VerdictInput) -> Check:
    """Rule 2: the equity curve must cover enough holding periods."""
    periods = data.periods
    if periods is not None and periods >= MIN_PERIODS:
        return Check(
            code="enough_periods",
            ok=True,
            text=f"資金曲線涵蓋 {periods} 個持有期間。",
        )
    if periods is None:
        text = "選得出股票的日子太少，畫不出資金曲線。"
    else:
        text = f"只有 {periods} 個持有期間（至少要 {MIN_PERIODS} 個），樣本不足以判斷。"
    return Check(code="enough_periods", ok=False, text=text)


def _check_history(data: VerdictInput) -> Check | None:
    """Rule 2b: a test that could only start late must still cover about half a year."""
    if not data.history_metrics or data.history_from is None or data.history_dates is None:
        return None
    names = "、".join(f"「{name}」" for name in data.history_metrics)
    opening = (
        f"{names}從 {data.history_from} 才有資料，所以只回測了之後的 {data.sample_dates} "
        f"個取樣日（全部歷史有 {data.history_dates} 個）"
    )
    if data.sample_dates >= MIN_HISTORY_DATES:
        return Check(code="enough_history", ok=True, text=f"{opening}。")
    return Check(
        code="enough_history",
        ok=False,
        text=(
            f"{opening}，不到半年；期間這麼短，結果很可能只是碰巧，要等資料累積更久才能當成依據。"
        ),
    )


def _check_beats_universe(data: VerdictInput) -> Check | None:
    """Rule 3: the held list must beat the liquid universe over the same window."""
    total = _num(data.total_return_pct)
    benchmark = _num(data.benchmark_return_pct)
    excess = _num(data.excess_return_pct)
    if total is None or benchmark is None or excess is None:
        return None
    ok = excess > 0
    if ok:
        text = (
            f"扣除手續費與證交稅後，這段期間報酬 {_pct(total)}，"
            f"同期全體流動股平均 {_pct(benchmark)}，高出 {_plain(excess)} 個百分點。"
        )
    else:
        text = (
            f"扣除手續費與證交稅後，這段期間報酬 {_pct(total)}，"
            f"同期全體流動股平均 {_pct(benchmark)}，落後 {_plain(excess)} 個百分點。"
        )
    return Check(code="beats_universe", ok=ok, text=text)


def _check_period_consistency(data: VerdictInput) -> Check | None:
    """Rule 4: how many holding periods beat the universe."""
    share = _num(data.period_win_share)
    periods = data.periods
    if share is None or periods is None:
        return None
    text = f"{periods} 個持有期間中，有 {round(share * 100)}% 的期間贏過全體平均。"
    return Check(code="period_consistency", ok=share >= MIN_WIN_SHARE, text=text)


def _check_both_halves(data: VerdictInput) -> Check | None:
    """Rule 5: the edge must show up on both halves of the sample."""
    early = _num(data.excess_early_pct)
    late = _num(data.excess_late_pct)
    if early is None or late is None:
        return None
    ok = early > 0 and late > 0
    if ok:
        text = (
            f"前段與後段的平均超額報酬都是正的（前段 {_signed(early)}、"
            f"後段 {_signed(late)} 個百分點）。"
        )
    else:
        text = (
            f"前段與後段表現不一致（前段 {_signed(early)}、後段 {_signed(late)} 個百分點），"
            "效果可能只出現在某一段時間。"
        )
    return Check(code="both_halves", ok=ok, text=text)


def _check_start_robust(data: VerdictInput) -> Check | None:
    """Rule 6: the result must not depend on where the window starts."""
    if not data.start_excess_pct:
        return None
    values = tuple(value for value in (_num(item) for item in data.start_excess_pct) if value)
    if not values:
        return None
    count = len(values)
    ok = all(value > 0 for value in values)
    if ok:
        if count == 1:
            text = f"換成晚 1 週開始，結果仍然贏過全體平均（超額 {_signed(values[0])} 個百分點）。"
        else:
            text = (
                f"換成晚 1 到 {count} 週開始，結果仍然贏過全體平均"
                f"（超額 {_signed(min(values))} 到 {_signed(max(values))} 個百分點）。"
            )
    else:
        losers = sum(1 for value in values if value <= 0)
        text = (
            f"換成晚幾週開始，{count} 種起點中有 {losers} 種輸給全體平均，"
            "結果和起始時間點有關，可能帶有運氣成分。"
        )
    return Check(code="start_robust", ok=ok, text=text)


def _check_drawdown(data: VerdictInput) -> Check | None:
    """Rule 7: the fall must not be much deeper than the universe's."""
    own = _num(data.max_drawdown_pct)
    benchmark = _num(data.benchmark_max_drawdown_pct)
    if own is None or benchmark is None:
        return None
    ok = own >= benchmark - MAX_EXTRA_DRAWDOWN
    if ok:
        text = f"期間最大回落 {_pct(own)}，全體平均是 {_pct(benchmark)}。"
    else:
        text = (
            f"期間最大回落 {_pct(own)}，比全體平均的 {_pct(benchmark)} 深了超過 "
            f"{int(MAX_EXTRA_DRAWDOWN)} 個百分點，過程中要承受的虧損較大。"
        )
    return Check(code="drawdown", ok=ok, text=text)


def _level(checks: list[Check], beats: Check | None) -> str:
    """pass only when every produced check is ok; fail when the comparison is missing."""
    if beats is None or not beats.ok:
        return "fail"
    if all(check.ok for check in checks):
        return "pass"
    return "weak"


def _find(checks: list[Check], code: str) -> Check | None:
    """The check with this code, or None when it was skipped."""
    for check in checks:
        if check.code == code:
            return check
    return None


def _caveats(data: VerdictInput) -> tuple[str, ...]:
    """The standing warnings, then the ones this backtest earned."""
    notes = [
        "這是用過去資料回算的結果，不代表未來，也不是投資建議。",
        "歷史只有一年多，而且以多頭為主，數字會隨資料累積而改變。",
    ]
    cost = _num(data.cost_paid_pct)
    if cost is not None:
        notes.append(f"期間累計付出的手續費與證交稅約占起始資金的 {cost:.2f}%，未計滑價。")
    if data.tried_before >= 1:
        notes.append(
            f"你已經測試過 {data.tried_before} 個不同的策略；在同一段歷史上試得越多，"
            "越容易剛好碰到一個過去看起來很好的。"
        )
    return tuple(notes)


def _num(value: float | None) -> float | None:
    """A finite float, or None: missing, nan and infinite values are all treated as absent."""
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _pct(value: float) -> str:
    """A percentage with an explicit sign and two decimals."""
    return f"{_clean(value):+.2f}%"


def _signed(value: float) -> str:
    """A percentage-point figure with an explicit sign and two decimals."""
    return f"{_clean(value):+.2f}"


def _plain(value: float) -> str:
    """A percentage-point figure without a sign, for sentences that say 高出 or 落後."""
    return f"{abs(_clean(value)):.2f}"


def _clean(value: float) -> float:
    """Turn -0.0 into 0.0 so a zero never prints with a minus sign."""
    return 0.0 if value == 0 else value
