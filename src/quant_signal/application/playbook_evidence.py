"""The evidence behind a playbook verdict: facts with their source, reference levels, the
contradictions between them and the estimated margin usage. Pure: no I/O.

Every number is formatted here (``Fact.text``); screens and models only use that text. A missing
input goes to ``missing``, never stands in as zero. Percentages are percent (5.0 = 5%).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from quant_signal.domain.market_timing import MarketTiming
from quant_signal.domain.playbook import (
    Contradiction,
    Fact,
    FactGrade,
    Level,
    MissingFact,
    Odds,
    Rulebook,
)
from quant_signal.quant.paper_calendar import next_trading_day
from quant_signal.quant.price_levels import PriceLevels, dip_price, loss_per_100k

# Share of the listed shares that may be bought on margin (the usual 25% quota).
MARGIN_QUOTA_SHARE = 0.25
SHARES_PER_LOT = 1000
# Thresholds of the contradiction sentences.
FAR_ABOVE_MA60_PCT = 20.0
EX_DATE_SESSIONS = 5

SNAPSHOT_SOURCE = "本站選股快照"
PRICE_SOURCE = "證交所／櫃買中心日收盤行情"
INDEX_SOURCE = "大盤指數收盤"
STATS_SOURCE = "本站依規則重播歷史資料"

# fact id -> (snapshot metric, label, unit, decimals, show the sign)
_METRIC_FACTS = {
    "trend.ret_5d": ("ret_5d", "近 5 日報酬", "%", 1, True),
    "trend.ret_20d": ("ret_20d", "近 20 日報酬", "%", 1, True),
    "trend.ret_60d": ("ret_60d", "近 60 日報酬", "%", 1, True),
    "trend.high_52w_gap_pct": ("high_52w_gap_pct", "距 52 週高點", "%", 1, True),
    "trend.ma20_gap_pct": ("ma20_gap_pct", "距 20 日均線", "%", 1, True),
    "trend.ma60_gap_pct": ("ma60_gap_pct", "距 60 日均線", "%", 1, True),
    "revenue.yoy": ("revenue_yoy_pct", "營收年增率", "%", 1, True),
    "revenue.surprise": ("revenue_surprise", "營收驚奇", "個標準差", 2, True),
    "revenue.vs_12m_high": ("revenue_vs_12m_high_pct", "營收相對前 12 月高點", "%", 1, True),
    "revenue.yoy_3m": ("revenue_yoy_3m_pct", "近 3 月營收年增", "%", 1, True),
    "flow.margin_ratio_20d": (
        "margin_flow_ratio_20d",
        "融資 20 日增減佔成交量",
        "%",
        1,
        True,
    ),
    "flow.dealer_ratio_60d": (
        "dealer_flow_ratio_60d",
        "自營商 60 日買超佔成交量",
        "%",
        1,
        True,
    ),
    "flow.trust_streak": ("trust_streak", "投信連買賣日數", "日", 0, True),
}
_FIXED_GRADES: dict[str, FactGrade] = {"flow.trust_streak": "tested_useless"}


def month_day(day: date) -> str:
    return f"{day.month}/{day.day}"


def price_text(price: float) -> str:
    return f"{price:,.2f}".rstrip("0").rstrip(".") + " 元"


def number_text(value: float, unit: str = "", decimals: int = 1, *, signed: bool = False) -> str:
    text = f"{value:+,.{decimals}f}" if signed else f"{value:,.{decimals}f}"
    return text + unit if unit in ("", "%") else f"{text} {unit}"


def sessions_ahead(day: date, count: int) -> date:
    """``day`` moved ``count`` trading days ahead (closures not in the exchange calendar,
    e.g. for a typhoon, are not known in advance)."""
    for _ in range(count):
        day = next_trading_day(day)
    return day


def estimated_margin_usage_pct(
    balance_lots: int | None, market_cap: float | None, close: float | None
) -> float | None:
    """Margin balance against the usual quota, with the shares told from the market value.
    An estimate: the official quota of each stock is not stored."""
    if balance_lots is None or not market_cap or not close:
        return None
    quota_shares = market_cap / close * MARGIN_QUOTA_SHARE
    return balance_lots * SHARES_PER_LOT / quota_shares * 100 if quota_shares > 0 else None


@dataclass(frozen=True)
class MarketState:
    """Where the market rule stands after the close of ``as_of``."""

    as_of: date
    exposure: float | None  # None: it cannot be told (missing or too few index closes)
    index_name: str
    close: float | None = None
    # Only when the rule is the quarter-line rule the market card computes.
    timing: MarketTiming | None = None


@dataclass
class FactSheet:
    as_of: date
    grades: Mapping[str, FactGrade]
    facts: list[Fact] = field(default_factory=list)
    missing: list[MissingFact] = field(default_factory=list)

    def add(
        self,
        fact_id: str,
        label: str,
        value: Any,
        text: str,
        *,
        unit: str = "",
        source: str = SNAPSHOT_SOURCE,
        in_stats: bool = False,
        grade: FactGrade | None = None,
        as_of: date | None = None,
    ) -> None:
        """A None value is recorded as missing instead."""
        if value is None:
            self.missing.append(MissingFact(id=fact_id, label=label))
            return
        self.facts.append(
            Fact(
                id=fact_id,
                label=label,
                value=value,
                unit=unit,
                text=text,
                as_of=as_of or self.as_of,
                source=source,
                grade=grade or _FIXED_GRADES.get(fact_id) or self.grades.get(fact_id, "untested"),
                in_stats=in_stats,
            )
        )

    def number(
        self,
        fact_id: str,
        label: str,
        value: float | None,
        unit: str,
        decimals: int,
        *,
        signed: bool = False,
        **extra: Any,
    ) -> None:
        text = "" if value is None else number_text(value, unit, decimals, signed=signed)
        self.add(fact_id, label, value, text, unit=unit, **extra)

    def price(self, fact_id: str, label: str, value: float | None, **extra: Any) -> None:
        text = "" if value is None else price_text(value)
        extra.setdefault("source", PRICE_SOURCE)
        self.add(fact_id, label, value, text, unit="元", **extra)


def add_market_facts(sheet: FactSheet, market: MarketState) -> None:
    common = {"source": INDEX_SOURCE, "in_stats": True}
    exposure = market.exposure
    state = None if exposure is None else ("空手" if exposure <= 0 else "可進場")
    sheet.add("market.state", "大盤規則", state, state or "", **common)
    sheet.number(
        "market.exposure",
        "規則持股比例",
        None if exposure is None else exposure * 100,
        "%",
        0,
        **common,
    )
    timing = market.timing
    if timing is None:
        return
    line = timing.threshold
    sheet.number("market.line", "大盤均線", line.value if line else None, "點", 0, **common)
    sheet.number(
        "market.distance_pct",
        "大盤與均線距離",
        line.distance_pct if line else None,
        "%",
        1,
        signed=True,
        **common,
    )
    sheet.number(
        "market.move_needed_pct",
        "大盤到均線需漲跌",
        line.move_needed_pct if line else None,
        "%",
        1,
        signed=True,
        **common,
    )
    sheet.number("market.streak", "已連續日數", timing.streak_days, "日", 0, **common)
    sheet.number("market.days_needed", "改變還需日數", timing.days_needed, "日", 0, **common)
    sheet.number(
        "market.drawdown_pct",
        "大盤距一年高點",
        timing.high.distance_pct if timing.high else None,
        "%",
        1,
        signed=True,
        source=INDEX_SOURCE,
    )
    summary = timing.summary
    sheet.number(
        "market.rule_exits", "規則過去出場次數", summary.exits if summary else None, "次", 0,
        source=INDEX_SOURCE,
    )
    sheet.number(
        "market.rule_cheaper", "其中買回更便宜次數", summary.cheaper if summary else None, "次", 0,
        source=INDEX_SOURCE,
    )


def add_stock_facts(
    sheet: FactSheet,
    *,
    metrics: Mapping[str, Any],
    flags: list[str],
    margin_usage_pct: float | None,
) -> None:
    for fact_id, (key, label, unit, decimals, signed) in _METRIC_FACTS.items():
        sheet.number(fact_id, label, metrics.get(key), unit, decimals, signed=signed)
    for flag, label in (
        ("disposition", "處置股"),
        ("attention", "注意股"),
        ("high_pledge", "董監高質押"),
    ):
        present = flag in flags
        sheet.add(
            f"risk.{flag}", label, present, "是" if present else "否", grade="risk_only"
        )
    days = metrics.get("days_to_ex")
    if days is not None:
        sheet.number("risk.days_to_ex", "距除權息日", days, "日", 0, grade="risk_only")
    sheet.number(
        "risk.margin_usage_pct",
        "融資使用率（估計）",
        margin_usage_pct,
        "%",
        1,
        source="估計：融資餘額 ÷（推算股數 × 25%）",
        grade="risk_only",
    )


def add_price_facts(
    sheet: FactSheet, levels: PriceLevels, *, quoted_on: date | None = None
) -> None:
    """``quoted_on``: the day of the newest close, earlier than the sheet's for a stock that
    has stopped trading."""
    sheet.price("price.close", "收盤", levels.close, in_stats=True, as_of=quoted_on)
    sheet.number(
        "price.change_pct",
        "單日漲跌",
        levels.change_pct,
        "%",
        2,
        signed=True,
        source=PRICE_SOURCE,
        as_of=quoted_on,
    )
    for fact_id, label, value in (
        ("price.ma20", "20 日均線價", levels.ma20),
        ("price.ma60", "60 日均線價", levels.ma60),
        ("price.high60", "60 日高點", levels.high60),
        ("price.low60", "60 日低點", levels.low60),
        ("price.chase_line", "追高提醒線", levels.chase_line),
        ("price.limit_up", "隔日漲停", levels.limit_up),
        ("price.limit_down", "隔日跌停", levels.limit_down),
    ):
        if value is None and fact_id.startswith("price.limit_"):
            continue  # not shown (or no limit), which is not a gap in the data
        sheet.price(fact_id, label, value, as_of=quoted_on)
    sheet.number(
        "price.atr14_pct",
        "平常日波動",
        levels.atr14_pct,
        "%",
        1,
        source=PRICE_SOURCE,
        as_of=quoted_on,
    )


def add_odds_facts(sheet: FactSheet, prefix: str, odds: Odds) -> None:
    title = "歷史" if prefix == "odds" else "不看大盤"
    for key, label, unit, decimals, signed in (
        ("trades", "樣本筆數", "筆", 0, False),
        ("win_rate_pct", "勝率", "%", 0, False),
        ("avg_win_pct", "賺的平均", "%", 1, True),
        ("avg_loss_pct", "賠的平均", "%", 1, True),
        ("payoff", "賺賠比", "", 2, False),
        ("breakeven_win_pct", "打平勝率", "%", 0, False),
        ("expectancy_pct", "每筆平均", "%", 1, True),
        ("median_pct", "中位數", "%", 1, True),
        ("worst_pct", "最差一筆", "%", 1, True),
    ):
        sheet.number(
            f"{prefix}.{key}",
            f"{title}{label}",
            getattr(odds, key),
            unit,
            decimals,
            signed=signed,
            source=STATS_SOURCE,
            in_stats=True,
            as_of=odds.last_day,
        )


def reference_levels(
    levels: PriceLevels, *, rulebook: Rulebook, odds: Odds | None, etf: bool, close_note: str = ""
) -> list[Level]:
    """The reference prices of spec 1.2; ``odds`` supplies the usual deepest dip."""

    def level(key: str, label: str, price: float, note: str = "", **extra: Any) -> Level:
        change = round((price / levels.close - 1) * 100, 2)
        return Level(key=key, label=label, price=price, change_pct=change, note=note, **extra)

    out = [level("close", "收盤", levels.close, close_note)]
    for key, label, price, note in (
        ("ma20", "20 日均線價", levels.ma20, ""),
        ("ma60", "60 日均線價", levels.ma60, ""),
        ("high60", "60 日高點", levels.high60, ""),
        ("low60", "60 日低點", levels.low60, ""),
        ("chase_line", "追高提醒線", levels.chase_line, "收盤加一個平常日波動"),
        ("limit_up", "隔日漲停", levels.limit_up, ""),
        ("limit_down", "隔日跌停", levels.limit_down, ""),
    ):
        if price is not None:
            out.append(level(key, label, price, note))
    if odds is not None and odds.mae_p90_pct < 0:
        cost = rulebook.cost
        out.append(
            level(
                "typical_deep_dip",
                "常見的最深回落",
                dip_price(levels.close, odds.mae_p90_pct, etf=etf),
                f"過去每 10 筆約 1 筆在途中收盤跌到 {odds.mae_p90_pct:.0f}% 以下（盤中可能更深）。"
                "這是心理準備，不是停損點。",
                loss_per_100k=loss_per_100k(
                    odds.mae_p90_pct, buy_pct=cost.buy_pct, sell_pct=cost.sell_pct
                ),
            )
        )
    return out


def contradictions(
    *,
    as_of: date,
    listed_keep_top: Mapping[str, int],  # setup key -> keep_top, of the setups that selected it
    rank_now: Mapping[str, int | None],
    market_exposure: float | None,
    metrics: Mapping[str, Any],
    atr_pct: float | None,
) -> list[Contradiction]:
    out: list[Contradiction] = []

    def add(key: str, text: str, *fact_ids: str) -> None:
        out.append(Contradiction(key=key, text=text, fact_ids=list(fact_ids)))

    if listed_keep_top and market_exposure is not None and market_exposure <= 0:
        add("listed_market_off", "在名單內，但大盤空手。", "market.state")
    surprise, ret_5d = metrics.get("revenue_surprise"), metrics.get("ret_5d")
    if surprise is not None and surprise > 0 and ret_5d is not None and atr_pct is not None:
        if ret_5d < -atr_pct:
            add(
                "revenue_up_price_down",
                "營收強，但近 5 日跌幅大於一個平常日波動。",
                "revenue.surprise",
                "trend.ret_5d",
                "price.atr14_pct",
            )
    gap = metrics.get("ma60_gap_pct")
    if gap is not None and gap > FAR_ABOVE_MA60_PCT:
        add(
            "far_above_ma60",
            f"收盤高於 60 日均線 {FAR_ABOVE_MA60_PCT:g}% 以上。",
            "trend.ma60_gap_pct",
        )
    days = metrics.get("days_to_ex")
    if days is not None and days > 0:  # on the ex-date itself it is no longer ahead
        if as_of + timedelta(days=days) <= sessions_ahead(as_of, EX_DATE_SESSIONS):
            add("ex_date_near", f"{EX_DATE_SESSIONS} 個交易日內除權息。", "risk.days_to_ex")
    dropped = [
        key
        for key, keep_top in listed_keep_top.items()
        if rank_now.get(key) is None or rank_now[key] > keep_top
    ]
    if dropped:
        add(
            "rank_dropped_now",
            "名單日上榜，但最新名次已掉出續抱範圍。",
            *(f"stock.rank_now.{key}" for key in dropped),
        )
    return out
