"""Daily holdings review rules (每日持股檢視): pure functions, no I/O, no LLM.

Each rule looks at numbers the caller already read from storage and returns at most one
``Alert``: a kind, a severity and one plain sentence for an ordinary investor. The rules
only inform; nothing here sells, buys or places an order.

Severities, most urgent first:

* ``action`` (需要處理): a stop was crossed, the target was reached, a disposition stock,
  a signal that fell to its weakest category or by two categories, a very large position.
* ``watch``  (留意): close to a stop or target, a weaker signal, institutions that turned to
  selling, an attention stock, an ex-date within ``ex_date_watch_sessions`` sessions.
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
            f"收盤價 {_price(close)} 已跌到停損價 {_price(stop)} 以下，請決定要不要出場。",
        )
    gap = (close - stop) / close * 100
    if gap <= D(str(th.near_band_pct)):
        return Alert(
            "stop_loss",
            "watch",
            f"收盤價 {_price(close)} 只比停損價 {_price(stop)} 高 {float(gap):.1f}%，"
            "快碰到停損了。",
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
            f"收盤價 {_price(close)} 已達到目標價 {_price(target)}，可以考慮獲利了結。",
        )
    gap = (target - close) / close * 100
    if gap <= D(str(th.near_band_pct)):
        return Alert(
            "take_profit",
            "watch",
            f"收盤價 {_price(close)} 離目標價 {_price(target)} 只差 {float(gap):.1f}%，快達標了。",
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
            f"量化訊號從買進時的「{SIGNAL_LABEL[open_action or '']}」（{open_score:.0f} 分）"
            f"降到「{label}」（{now_score:.0f} 分）。"
        )
    else:
        text = f"量化訊號目前是「{label}」（{now_score:.0f} 分），偏弱。"
    return Alert("signal_turn", severity, text)


def _lots(shares: int) -> str:
    return f"{abs(round(shares / LOT)):,}"


def flow_alert(
    open_net_short: int | None,
    net_short: int | None,
    net_long: int | None,
    th: Thresholds = DEFAULT_THRESHOLDS,
) -> Alert | None:
    """Institutions were net buyers when the position opened and are net sellers now.

    Net figures are shares, the three institutions together. The rule: the ``flow_short``
    sessions up to the buy summed above zero, and BOTH the last ``flow_short`` and the last
    ``flow_long`` sessions sum below zero. A missing figure means no alert.
    """
    if open_net_short is None or net_short is None or net_long is None:
        return None
    if not (open_net_short > 0 and net_short < 0 and net_long < 0):
        return None
    return Alert(
        "flow_reversal",
        "watch",
        f"買進前 {th.flow_short_sessions} 天三大法人合計買超 {_lots(open_net_short)} 張，"
        f"現在近 {th.flow_short_sessions} 天賣超 {_lots(net_short)} 張、"
        f"近 {th.flow_long_sessions} 天賣超 {_lots(net_long)} 張，法人由買轉賣。",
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
    """An ex-dividend / ex-rights date inside the look-ahead window.

    ``sessions_away`` counts trading days from the review day to the ex-date (1 = the next
    session). Within ``ex_date_watch_sessions`` it is 留意, later 資訊.
    """
    label = EX_KIND_LABEL.get(kind, "除權息")
    parts: list[str] = []
    if cash_per_share:
        cash = int(Decimal(shares) * Decimal(str(cash_per_share)))  # whole NT$, rounded down
        parts.append(f"每股現金股利 {cash_per_share:g} 元，你的持股約可領 NT${cash:,}")
    if stock_per_share:
        added = int(Decimal(shares) * Decimal(str(stock_per_share)))
        parts.append(f"每股配 {stock_per_share:g} 股，約配 {added:,} 股")
    detail = "；".join(parts) if parts else "股利金額尚未公布"
    severity: Severity = "watch" if sessions_away <= th.ex_date_watch_sessions else "info"
    return Alert(
        "ex_date",
        severity,
        f"{ex_date.isoformat()}（{sessions_away} 個交易日後）{label}：{detail}。"
        "除權息當天股價會跟著調降，不是虧損。",
    )


def risk_flag_alert(kind: str, end_date: date | None, reason: str | None) -> Alert:
    """處置股 is 需要處理 (trading is restricted); 注意股 is 留意."""
    until = f"，期間到 {end_date.isoformat()}" if end_date else ""
    why = f"（{reason.strip()[:40]}）" if reason and reason.strip() else ""
    if kind == "disposition":
        return Alert(
            "risk_flag",
            "action",
            f"這檔是處置股{until}{why}，交易會受限制（例如改為分盤撮合），請留意流動性。",
        )
    return Alert("risk_flag", "watch", f"這檔被列為注意股{until}{why}，近期股價波動偏大。")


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
        f"這檔占帳戶總資產 {weight_pct:.1f}%，超過 {limit:g}%，單一持股比重偏高。",
    )


def sort_alerts(alerts: list[Alert]) -> list[Alert]:
    """Most urgent first; ties keep their order."""
    return sorted(alerts, key=lambda a: SEVERITY_RANK[a.severity])


def worst_severity(alerts: list[Alert]) -> Severity | None:
    return min((a.severity for a in alerts), key=SEVERITY_RANK.__getitem__, default=None)
