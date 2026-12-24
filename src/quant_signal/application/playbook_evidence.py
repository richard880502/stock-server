"""The evidence behind a playbook verdict: facts with their source, reference levels, the
contradictions between them and the estimated margin usage. Pure: no I/O.

Every number is formatted here (``Fact.text``); screens and models only use that text. A missing
input goes to ``missing``, never stands in as zero. Percentages are percent (5.0 = 5%).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median
from typing import Any

from quant_signal.domain.market_timing import MarketTiming
from quant_signal.domain.models import MarketFactorSnapshot, RiskFlag
from quant_signal.domain.playbook import (
    Contradiction,
    Fact,
    FactGrade,
    Level,
    MissingFact,
    Odds,
    OddsGrade,
    OddsSlice,
    Rulebook,
    RulebookSetup,
)
from quant_signal.quant.paper_calendar import next_trading_day
from quant_signal.quant.price_levels import PriceLevels, dip_price, loss_per_100k

# Share of the listed shares that may be bought on margin (the usual 25% quota).
MARGIN_QUOTA_SHARE = 0.25
SHARES_PER_LOT = 1000
# Thresholds of the contradiction sentences.
FAR_ABOVE_MA60_PCT = 20.0
EX_DATE_SESSIONS = 5
# The index facts look this far back.
INDEX_RETURN_SESSIONS = 20
LINE_CHANGE_SESSIONS = 5
# Fewer listed companies than this say nothing about an industry.
MIN_INDUSTRY_PEERS = 5

SNAPSHOT_SOURCE = "本站選股快照"
PRICE_SOURCE = "證交所／櫃買中心日收盤行情"
INDEX_SOURCE = "大盤指數收盤"
STATS_SOURCE = "本站依規則重播歷史資料"
RULE_SOURCE = "本站進出場規則"
DISPOSITION_SOURCE = "證交所／櫃買中心處置公告"

# What the two replayed records are called in labels and explanations.
RECORD_TITLE = "歷史"
IGNORED_TITLE = "大盤空手時仍照名單買"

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
    if round(value, decimals) == 0:
        value, signed = 0.0, False  # never "-0.0" or "+0.0"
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
    return_20d_pct: float | None = None
    line_change_5d: float | None = None  # points the average moved over the last 5 sessions


def index_moves(closes: Sequence[float], window: int) -> tuple[float | None, float | None]:
    """The index's 20-session return and how many points its ``window`` average moved over the
    last 5 sessions (``closes`` oldest first); None with too little history."""
    change = moved = None
    if len(closes) > INDEX_RETURN_SESSIONS:
        change = round((closes[-1] / closes[-1 - INDEX_RETURN_SESSIONS] - 1) * 100, 2)
    if len(closes) >= window + LINE_CHANGE_SESSIONS:
        before = closes[-window - LINE_CHANGE_SESSIONS : -LINE_CHANGE_SESSIONS]
        moved = round((sum(closes[-window:]) - sum(before)) / window, 2)
    return change, moved


def crossed(exposure: float, distance_pct: float) -> bool:
    """Whether the index is already on the side of its line that will change the state, so
    only days in a row are missing, not a price move."""
    return distance_pct < 0 if exposure > 0 else distance_pct > 0


def line_moved_text(points: float | None) -> str:
    """How the average moved, e.g. ``近 5 日下移 430 點``; empty when it cannot be told."""
    if points is None:
        return ""
    if abs(points) < 0.5:
        return f"近 {LINE_CHANGE_SESSIONS} 日幾乎沒動"
    side = "上移" if points > 0 else "下移"
    return f"近 {LINE_CHANGE_SESSIONS} 日{side} {abs(points):,.0f} 點"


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
        "大盤到今天的均線需漲跌",
        line.move_needed_pct if line else None,
        "%",
        1,
        signed=True,
        **common,
    )
    if line is not None and exposure is not None:
        above, turn = ("下", "轉為空手") if exposure > 0 else ("上", "轉為可進場")
        if crossed(exposure, line.distance_pct):
            sheet.number(
                "market.streak",
                f"大盤已在均線{above}方連續日數",
                timing.streak_days,
                "日",
                0,
                **common,
            )
            sheet.number(
                "market.days_needed",
                f"大盤規則{turn}還需日數（要一直在均線{above}方）",
                timing.days_needed,
                "日",
                0,
                **common,
            )
        else:
            # Before the crossing "3 more days" would read as three days from now.
            cross = "跌破" if exposure > 0 else "站上"
            text = f"{cross}均線後，要連續 {timing.confirm} 日收盤在均線{above}才{turn}"
            sheet.add("market.confirm_rule", "大盤規則改變的條件", text, text, **common)
            sheet.number(
                "market.confirm_days", f"{cross}均線要連續確認的日數", timing.confirm, "日", 0,
                **common,
            )
    sheet.number(
        "market.ret_20d", "大盤近 20 日報酬", market.return_20d_pct, "%", 1, signed=True,
        source=INDEX_SOURCE,
    )
    sheet.number(
        "market.line_change_5d", "大盤均線近 5 日變化", market.line_change_5d, "點", 0, signed=True,
        source=INDEX_SOURCE,
    )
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
    period = metrics.get("revenue_period")
    period_end = _month_end(period) if period else None
    sheet.add(
        "revenue.period",
        "營收月份",
        period,
        f"{period_end.month} 月營收" if period_end else "",
        as_of=period_end,
    )
    for fact_id, (key, label, unit, decimals, signed) in _METRIC_FACTS.items():
        # Revenue is about its month, not about the day the snapshot was taken.
        as_of = period_end if fact_id.startswith("revenue.") else None
        sheet.number(fact_id, label, metrics.get(key), unit, decimals, signed=signed, as_of=as_of)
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


def _month_end(period: str) -> date:
    """The last day of a ``2026-11`` month."""
    year, month = (int(part) for part in period.split("-"))
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def disposition_until(flags: Iterable[RiskFlag], as_of: date) -> date | None:
    """The last announced day of the 處置 running on ``as_of``, with every announced period that
    follows it without a trading day between; None when no announcement gives one. The end date
    of a 注意股 is filled in by the program, so it is never used."""
    periods = sorted(
        (flag.start_date, flag.end_date)
        for flag in flags
        if flag.kind == "disposition" and flag.end_date
    )
    until = max((end for start, end in periods if start <= as_of <= end), default=None)
    for start, end in periods:
        if until is not None and start <= next_trading_day(until):
            until = max(until, end)
    return until


def disposition_until_text(until: date) -> str:
    return f"目前公告到 {month_day(until)}"


def add_disposition_facts(sheet: FactSheet, until: date | None) -> None:
    """Only for a stock under 處置. The end can still be extended by a new announcement."""
    extra = {"grade": "risk_only", "source": DISPOSITION_SOURCE}
    if until is None:
        sheet.add("risk.disposition_until", "處置結束日", None, "", **extra)
        return
    left, day = 0, next_trading_day(sheet.as_of)
    while day <= until:
        left, day = left + 1, next_trading_day(day)
    sheet.add(
        "risk.disposition_until",
        "處置期間（結束後要等下一次名單日重新判斷）",
        until.isoformat(),
        disposition_until_text(until),
        **extra,
    )
    sheet.number(
        "risk.disposition_sessions_left", "處置剩餘交易日", left, "個交易日", 0, **extra
    )


def add_context_facts(
    sheet: FactSheet,
    row: MarketFactorSnapshot,
    rows: Iterable[MarketFactorSnapshot],
    *,
    min_turnover: float,
) -> None:
    """At most five facts beyond the rules' own inputs, none of them tested. They only describe,
    so a missing one is left out instead of being reported as a gap."""
    extra = {"grade": "untested"}
    if row.industry_name:
        sheet.add("stock.industry", "產業", row.industry_name, row.industry_name, **extra)
    own = row.metrics.get("ret_60d")
    if row.industry_code and own is not None:
        peers = [
            other.metrics["ret_60d"]
            for other in rows
            if other.industry_code == row.industry_code
            and other.symbol != row.symbol
            and other.metrics.get("ret_60d") is not None
            and (other.avg_turnover_20d or other.metrics.get("avg_turnover_20d") or 0)
            >= min_turnover
        ]
        if len(peers) >= MIN_INDUSTRY_PEERS:
            sheet.number(
                "trend.vs_industry_60d",
                "近 60 日報酬與同產業中位數的差",
                own - median(peers),
                "個百分點",
                1,
                signed=True,
                **extra,
            )
    for fact_id, key, label, decimals, signed in (
        ("flow.foreign_ratio_60d", "foreign_flow_ratio_60d", "外資 60 日買超佔成交量", 1, True),
        ("value.pe_percentile", "pe_percentile_250d", "本益比在自己近一年的百分位", 0, False),
        ("flow.margin_change_20d", "margin_change_20d_pct", "融資餘額 20 日變化", 1, True),
    ):
        value = row.metrics.get(key)
        if value is not None:
            sheet.number(fact_id, label, value, "%", decimals, signed=signed, **extra)


def add_rule_facts(sheet: FactSheet, setups: Sequence[RulebookSetup]) -> None:
    """The ranks at which a list lets a stock in and keeps it."""
    common = {"unit": "名", "source": RULE_SOURCE, "in_stats": True}
    for setup in setups:
        for name, label, value in (
            ("top_n", "名單只取", setup.top_n),
            ("keep_top", "續抱範圍", setup.keep_top),
        ):
            sheet.add(
                f"rule.{name}.{setup.key}", f"{setup.label}{label}", value, f"前 {value} 名",
                **common,
            )


def add_entry_facts(
    sheet: FactSheet,
    *,
    sessions_left: int | None,
    valid_until: date | None,
    next_review: date | None,
) -> None:
    """How long the current list counts and when the next one comes; what does not apply (no
    list, or an expired one) is left out."""
    common = {"source": RULE_SOURCE, "in_stats": True}
    if sessions_left is not None:
        text = number_text(sessions_left, "個交易日", 0)
        if sessions_left == 0:  # still valid today
            text += "（今天是最後一個有效日）"
        sheet.add(
            "entry.sessions_left", "今天之後這次名單還有效", sessions_left, text,
            unit="個交易日", **common,
        )
    for fact_id, label, day in (
        ("entry.valid_until", "這次名單有效到", valid_until),
        ("entry.next_review", "下一次名單日", next_review),
    ):
        if day is not None:
            sheet.add(fact_id, label, day.isoformat(), month_day(day), **common)


def add_price_facts(
    sheet: FactSheet, levels: PriceLevels, *, quoted_on: date | None = None
) -> None:
    """``quoted_on``: the day of the newest close, earlier than the sheet's for a stock that
    has stopped trading."""
    sheet.price("price.close", "收盤", levels.close, as_of=quoted_on)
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


def add_odds_facts(
    sheet: FactSheet, prefix: str, odds: Odds, *, min_trades: int = 0, by_year: bool = False
) -> None:
    """One replayed record (``odds``: following every rule; ``odds_ignored``: see
    ``record_notes``). A slice with fewer than ``min_trades`` trades says so in its text and is
    not marked as tested data."""
    title = RECORD_TITLE if prefix == "odds" else f"{IGNORED_TITLE}："
    common: dict[str, Any] = {"source": STATS_SOURCE, "as_of": odds.last_day}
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
        ("excess_pct", "每筆平均比同日買進所有流動股多", "%", 1, True),
        ("expectancy_low", "每筆平均的誤差下限", "%", 1, True),
        ("expectancy_high", "每筆平均的誤差上限", "%", 1, True),
        ("median_sessions", "通常持有交易日", "日", 0, False),
        ("after_design_trades", "規則訂定後才進場的筆數", "筆", 0, False),
    ):
        sheet.number(
            f"{prefix}.{key}",
            f"{title}{label}",
            getattr(odds, key),
            unit,
            decimals,
            signed=signed,
            in_stats=True,
            **common,
        )

    def part(fact_id: str, label: str, found: OddsSlice, lead: str = "") -> None:
        text = lead + number_text(found.expectancy_pct, "%", 1, signed=True)
        small = found.trades < min_trades
        if small:
            text += f"（只有 {found.trades} 筆，樣本少）"
            label += "（樣本少）"
        sheet.add(
            fact_id, f"{title}{label}", found.expectancy_pct, text, unit="%",
            in_stats=not small, **common,
        )

    for key, label, found in (("early", "前段", odds.early), ("late", "後段", odds.late)):
        if found is not None:
            part(f"{prefix}.{key}_expectancy_pct", f"{label}每筆平均", found)
    for found in odds.by_year if by_year else []:
        # The year is in the text: a model may not write it by hand.
        part(
            f"{prefix}.year_{found.label}_expectancy_pct",
            f"{found.label} 年每筆平均",
            found,
            f"{found.label} 年平均每筆 ",
        )


def add_designed_on_fact(sheet: FactSheet, designed_on: date) -> None:
    """Under ``odds.`` because it is about how far the replayed record can be trusted."""
    sheet.add(
        "odds.designed_on",
        "規則訂定日（之前的歷史成績會偏樂觀）",
        designed_on.isoformat(),
        f"{designed_on.year}/{month_day(designed_on)}",
        source=RULE_SOURCE,
        in_stats=True,
    )


# --------------------------------------------------------------------------- for the debate


def record_notes(facts: Iterable[Fact]) -> list[str]:
    """What the replayed records among ``facts`` measure, and which one fits the market now."""
    by_id = {fact.id: fact for fact in facts}
    notes = []
    if any(fact_id.startswith("odds.") for fact_id in by_id):
        notes.append(f"「{RECORD_TITLE}」（odds.*）是遵守全部規則（含大盤規則）的紀錄。")
    if any(fact_id.startswith("odds_ignored.") for fact_id in by_id):
        note = (
            f"「{IGNORED_TITLE}」（odds_ignored.*）只含大盤規則空手期間公布的名單："
            "照樣買進，也不因為大盤轉弱而賣出。"
        )
        exposure = by_id.get("market.exposure")
        if exposure is not None:
            note += (
                "現在大盤規則空手，這份紀錄才對應現在的情況。"
                if exposure.value <= 0
                else "現在大盤規則可進場，這份紀錄不是現在的情況。"
            )
        notes.append(note)
    if notes:
        notes.append("歷史紀錄是整份名單的成績，不是這檔股票自己的成績。")
    return notes


_GRADE_TEXT: dict[OddsGrade, str] = {
    "enough": "達到門檻：樣本足夠，每筆平均、超額與前後段都大於零",
    "weak": "未達門檻：每筆平均大於零，但超額或前後段沒有全部大於零",
    "poor": "未達門檻：樣本不足，或每筆平均沒有大於零",
}


def evidence_grade_text(grade: OddsGrade | None) -> str:
    """The grade of the primary list's record in words; empty without one."""
    return _GRADE_TEXT[grade] if grade else ""


def compact_fact(fact: Fact, payload_day: date) -> dict[str, Any]:
    """A fact as a model reads it, without what the prompt states once as the default: grade
    ``untested``, not in the win rate, dated ``payload_day``, no unit."""
    out: dict[str, Any] = {"id": fact.id, "label": fact.label, "text": fact.text}
    if fact.unit:
        out["unit"] = fact.unit
    if fact.grade != "untested":
        out["grade"] = fact.grade
    if fact.in_stats:
        out["in_win_rate"] = True
    if fact.as_of != payload_day:
        out["as_of"] = fact.as_of.isoformat()
    return out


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
    sessions_left: int | None = None,  # of the current list, for a listed stock
    market_days_needed: int | None = None,  # closes the market rule needs at the very least
    next_review: date | None = None,
) -> list[Contradiction]:
    out: list[Contradiction] = []

    def add(key: str, text: str, *fact_ids: str) -> None:
        out.append(Contradiction(key=key, text=text, fact_ids=list(fact_ids)))

    if listed_keep_top and market_exposure is not None and market_exposure <= 0:
        add("listed_market_off", "在名單內，但大盤空手。", "market.state")
        if (
            sessions_left is not None
            and market_days_needed is not None
            and sessions_left < market_days_needed
            and next_review is not None
        ):
            add(
                "list_expires_first",
                "大盤規則最快也要等這次名單到期後才會轉為可進場，"
                f"到時看的是之後名單（下一次 {month_day(next_review)}）的名次。",
                "market.state",
                "entry.sessions_left",
                "entry.next_review",
            )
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
