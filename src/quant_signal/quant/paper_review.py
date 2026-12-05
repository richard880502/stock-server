"""Daily holdings review rules (每日持股檢視): pure functions, no I/O, no LLM.

Each rule looks at numbers the caller already read from storage and returns at most one
``Alert``: a kind, a severity and one plain sentence for an ordinary investor. The rules
only inform; nothing here sells, buys or places an order.

Every sentence describes what the data says; none tells the reader what to do.

Severities, most prominent first (the labels are descriptive, not advice):

* ``action`` (已觸及): a stop was crossed, the target was reached, a disposition stock,
  a signal that fell to its weakest category or by two categories, a very large position.
* ``watch``  (接近或變化): close to a stop or target, a weaker signal, institutions that
  turned to selling, an attention stock, an ex-date within ``ex_date_watch_sessions``
  sessions.
* ``info``   (資訊): no stop price on file, a later ex-date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Severity = Literal["action", "watch", "info"]
SEVERITY_RANK: dict[str, int] = {"action": 0, "watch": 1, "info": 2}

D = Decimal
LOT = 1000

# Signal categories, weakest first (the ``SignalAction`` values of the signal engine) and
# the labels the stock page shows for them.
SIGNAL_RANK = {"avoid": 0, "reduce": 1, "hold": 2, "increase": 3}
SIGNAL_LABEL = {
    "increase": "偏多配置",
    "hold": "維持觀察",
    "reduce": "降低風險",
    "avoid": "暫停進場",
}
EX_KIND_LABEL = {"ex_dividend": "除息", "ex_rights": "除權", "ex_rights_dividend": "除權息"}


@dataclass(frozen=True)
class Thresholds:
    """Every number a rule compares against, in one place (also served to the page)."""

    near_band_pct: float = 3.0  # "close to" a stop or target: within this % of the close
    concentration_watch_pct: float = 30.0  # one position's share of account equity
    concentration_action_pct: float = 50.0
    ex_date_sessions: int = 10  # look ahead this many sessions for an ex-date
    ex_date_watch_sessions: int = 2  # an ex-date this close is 留意, a later one 資訊
    flow_short_sessions: int = 5
    flow_long_sessions: int = 20
    # Each institutional net (the 5 sessions before the buy, the last 5, the last 20) must be
    # at least this % of the stock's traded volume over the last 20 sessions. The three
    # institutions' net is small noise when it is a sliver of what trades in a month; half a
    # percent of a month's volume filters out nets of a few lots without hiding real turns.
    flow_min_volume_pct: float = 0.5


DEFAULT_THRESHOLDS = Thresholds()


@dataclass(frozen=True)
class Alert:
    kind: str
    severity: Severity
    message: str


def _price(value: Decimal | float) -> str:
    return f"{float(value):,.2f}".rstrip("0").rstrip(".")


def distance_pct(close: Decimal, level: Decimal) -> float:
    """Where ``level`` sits relative to ``close``, in percent of the close (a stop below the
    close is negative, a target above it positive)."""
    return round(float((level - close) / close * 100), 2)


def stop_alert(close: Decimal, stop: Decimal, th: Thresholds = DEFAULT_THRESHOLDS) -> Alert | None:
    """Crossed (close <= stop) is 需要處理; within the band above the stop is 留意."""
    if close <= stop:
        return Alert(
            "stop_loss",
            "action",
            f"收盤價 {_price(close)} 已到達或跌破停損價 {_price(stop)}。",
        )
    gap = (close - stop) / close * 100
    if gap <= D(str(th.near_band_pct)):
        return Alert(
            "stop_loss",
            "watch",
            f"收盤價 {_price(close)} 比停損價 {_price(stop)} 高 {float(gap):.1f}%，已很接近。",
        )
    return None


def target_alert(
    close: Decimal, target: Decimal, th: Thresholds = DEFAULT_THRESHOLDS
) -> Alert | None:
    """Reached (close >= target) is 需要處理; within the band below it is 留意."""
    if close >= target:
        return Alert(
            "take_profit",
            "action",
            f"收盤價 {_price(close)} 已到達或突破目標價 {_price(target)}。",
        )
    gap = (target - close) / close * 100
    if gap <= D(str(th.near_band_pct)):
        return Alert(
            "take_profit",
            "watch",
            f"收盤價 {_price(close)} 離目標價 {_price(target)} 還差 {float(gap):.1f}%，已很接近。",
        )
    return None


def no_stop_alert() -> Alert:
    return Alert("no_stop", "info", "這筆持股沒有設定停損價。")


def signal_alert(
    now_action: str, now_score: float, open_action: str | None, open_score: float | None
) -> Alert | None:
    """The stock's own signal is weak now, or fell at least one category since the buy.

    ``avoid`` now, or a fall of two or more categories, is 需要處理; ``reduce`` now or any
    other fall is 留意. A signal that is ``hold`` / ``increase`` and did not fall is no alert.
    """
    if now_action not in SIGNAL_RANK:
        return None
    now_rank = SIGNAL_RANK[now_action]
    dropped = 0
    if open_action in SIGNAL_RANK and open_score is not None:
        dropped = max(0, SIGNAL_RANK[open_action] - now_rank)
    bearish = now_rank <= SIGNAL_RANK["reduce"]
    if not bearish and not dropped:
        return None
    severity: Severity = "action" if now_action == "avoid" or dropped >= 2 else "watch"
    label = SIGNAL_LABEL[now_action]
    if dropped:
        text = (
            f"量化訊號從買進前一個交易日的「{SIGNAL_LABEL[open_action or '']}」"
            f"（{open_score:.0f} 分）降到「{label}」（{now_score:.0f} 分）。"
        )
    else:
        text = f"量化訊號目前是「{label}」（{now_score:.0f} 分）。"
    return Alert("signal_turn", severity, text)


def _amount(shares: int) -> str:
    """Lots (張) from one lot up, plain shares below it, so a small net never reads "0 張"."""
    shares = abs(shares)
    if shares >= LOT:
        return f"{round(shares / LOT):,} 張"
    return f"{shares:,} 股"


def flow_alert(
    open_net_short: int | None,
    net_short: int | None,
    net_long: int | None,
    volume_long: int | None,
    th: Thresholds = DEFAULT_THRESHOLDS,
) -> Alert | None:
    """Institutions were net buyers before the position opened and are net sellers now.

    Net figures are shares, the three institutions together. ``open_net_short`` is the
    ``flow_short`` sessions ending the session BEFORE the buy; ``net_short`` / ``net_long``
    are the last ``flow_short`` / ``flow_long`` sessions; ``volume_long`` is the stock's
    traded shares over the last ``flow_long`` sessions. The rule: buying before the buy, and
    selling over BOTH recent windows, each at least ``flow_min_volume_pct`` of
    ``volume_long``. A missing figure means no alert.
    """
    if open_net_short is None or net_short is None or net_long is None or not volume_long:
        return None
    floor = volume_long * th.flow_min_volume_pct / 100
    if not (open_net_short >= floor and net_short <= -floor and net_long <= -floor):
        return None
    return Alert(
        "flow_reversal",
        "watch",
        f"買進前 {th.flow_short_sessions} 個交易日三大法人合計買超 {_amount(open_net_short)}"
        f"；最近 {th.flow_short_sessions} 個交易日合計賣超 {_amount(net_short)}"
        f"、最近 {th.flow_long_sessions} 個交易日合計賣超 {_amount(net_long)}。",
    )


def ex_date_alert(
    *,
    kind: str,
    ex_date: date,
    sessions_away: int,
    shares: int,
    cash_per_share: float | None,
    stock_per_share: float | None,
    th: Thresholds = DEFAULT_THRESHOLDS,
) -> Alert:
    """An ex-dividend / ex-rights date today or inside the look-ahead window.

    ``sessions_away`` counts trading days from the review day to the ex-date: 0 is today,
    1 the next session. Today and within ``ex_date_watch_sessions`` it is 接近或變化, later
    資訊.
    """
    label = EX_KIND_LABEL.get(kind, "除權息")
    parts: list[str] = []
    if cash_per_share:
        cash = int(Decimal(shares) * Decimal(str(cash_per_share)))  # whole NT$, rounded down
        parts.append(f"每股現金股利 {cash_per_share:g} 元，依目前持股約 NT${cash:,}")
    if stock_per_share:
        added = int(Decimal(shares) * Decimal(str(stock_per_share)))
        parts.append(f"每股配 {stock_per_share:g} 股，依目前持股約配 {added:,} 股")
    detail = "；".join(parts) if parts else "股利金額尚未公布"
    severity: Severity = "watch" if sessions_away <= th.ex_date_watch_sessions else "info"
    when = "今天" if sessions_away == 0 else f"{ex_date.isoformat()}（{sessions_away} 個交易日後）"
    return Alert(
        "ex_date",
        severity,
        f"{when}{label}：{detail}。除權息當天股價會依股利調降，不是虧損。",
    )


def risk_flag_alert(kind: str, end_date: date | None, reason: str | None) -> Alert:
    """處置股 is 已觸及 (trading is restricted); 注意股 is 接近或變化."""
    until = f"，期間到 {end_date.isoformat()}" if end_date else ""
    why = f"（{reason.strip()[:40]}）" if reason and reason.strip() else ""
    if kind == "disposition":
        return Alert(
            "risk_flag",
            "action",
            f"這檔是處置股{until}{why}，交易受到限制（例如改為分盤撮合）。",
        )
    return Alert("risk_flag", "watch", f"這檔被列為注意股{until}{why}。")


def concentration_alert(weight_pct: float, th: Thresholds = DEFAULT_THRESHOLDS) -> Alert | None:
    """One position's share of account equity at or above the thresholds."""
    if weight_pct >= th.concentration_action_pct:
        severity: Severity = "action"
        limit = th.concentration_action_pct
    elif weight_pct >= th.concentration_watch_pct:
        severity = "watch"
        limit = th.concentration_watch_pct
    else:
        return None
    return Alert(
        "concentration",
        severity,
        f"這檔占帳戶總資產 {weight_pct:.1f}%，達 {limit:g}% 以上。",
    )


def sort_alerts(alerts: list[Alert]) -> list[Alert]:
    """Most urgent first; ties keep their order."""
    return sorted(alerts, key=lambda a: SEVERITY_RANK[a.severity])


def worst_severity(alerts: list[Alert]) -> Severity | None:
    return min((a.severity for a in alerts), key=SEVERITY_RANK.__getitem__, default=None)
