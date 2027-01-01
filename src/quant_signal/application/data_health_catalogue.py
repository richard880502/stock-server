"""The catalogue of collected datasets: one place that says, for each, what it is, where it
comes from, when it is expected and how to count "what arrived for day D" from storage.

Adding a dataset to the app means adding one entry here; ``tests/test_data_health_catalogue.py``
fails when a table the workers write is neither listed nor explicitly left out.

Expected times are Taipei time. ``ready`` is the moment from which absence counts as a miss:
the source's documented publication time plus the slack of the worker's last retry pass, so a
dataset is never shown as missing before it is due (publication times:
``application/publication_time.py``, ``application/international_data.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import time, timedelta
from typing import Literal

from quant_signal.application.data_health_ports import Measure
from quant_signal.settings import Settings

Calendar = Literal["tw", "every_day", "night", "us", "fx", "weekly", "monthly", "quarterly"]
Cadence = Literal["daily", "every_day", "weekly", "monthly", "quarterly"]

PERIODIC: frozenset[str] = frozenset({"weekly", "monthly", "quarterly"})


@dataclass(frozen=True)
class Schedule:
    """When the data of one day (or period) is due."""

    calendar: Calendar
    # tw / every_day / fx: clock time from which the day's data counts as missing.
    ready: time = time(19, 0)
    # Extra Taiwan sessions the source lags by (day trading is final two sessions later).
    lag_sessions: int = 0
    # Series key of the international table (night / us).
    series: str | None = None
    # Slack added to a documented publication moment.
    grace: timedelta = timedelta(hours=1)
    # monthly: day of the next month the statutory deadline falls on.
    deadline_day: int | None = None


@dataclass(frozen=True)
class DatasetSpec:
    key: str
    name: str
    group: str
    origin: str
    cadence: Cadence
    cadence_note: str
    measure: Measure
    schedule: Schedule
    # False for counts that legitimately swing from day to day (announcements, posts).
    check_partial: bool = True
    note: str | None = None
    # Whether the collector of this dataset is switched on in the settings (None: always).
    # A switched-off dataset is shown as 已停用 and never counted as missing.
    enabled: Callable[[Settings], bool] | None = None
    # Key of a dataset that arrives in the same file: a day on which that one has rows and this
    # one has none is a day the product did not trade, not a miss (thin night futures).
    follows: str | None = None


# Tables the workers write that the page deliberately does not track, with the reason.
EXCLUDED_TABLES: dict[str, str] = {
    "broker_branch_flows_daily": "券商分點資料目前沒有任何收錄來源",
    "market_symbols": "分鐘線的代號對照表",
    "quote_latest": "即時報價快取，只保留最新一筆",
    "market_industries": "產業分類，只在分類異動時更新",
    "news_items": "個股新聞搜尋結果的明細（每日量由「個股新聞搜尋」監看）",
    "news_daily": "由新聞源與個股新聞算出的每日彙總",
    "market_environment_snapshots": "運算結果快照，不是收錄的資料",
    "signal_snapshots": "運算結果快照，不是收錄的資料",
    "chip_flow_snapshots": "運算結果快照，不是收錄的資料",
    "backtest_jobs": "使用者的回測工作",
    "social_posts": "由「PTT 股票板」的成功執行次數監看",
    "social_post_symbols": "貼文與股票的對照",
    "social_post_observations": "貼文推噓數的觀測",
    "social_state": "封鎖狀態",
    "social_runs": "由「PTT 股票板」監看",
    "news_feed_state": "新聞源的連線狀態（顯示在外部來源表）",
    "regulator_notices": "主管機關公告：沒有新公告的日子是正常的，連線狀態顯示在外部來源表",
    "factor_study_reports": "運算結果，不是收錄的資料",
    "screener_panel_days": "因子成效研究時存下的選股快照，運算用的中間資料，不是收錄的資料",
    "strategy_runs": "使用者的策略實驗紀錄，不是收錄的資料",
    "fetch_coverage": "收錄紀錄本身",
    "sync_jobs": "同步工作紀錄（顯示在外部來源表）",
    "usage_counters": "使用者的用量（顯示在外部來源表）",
    "corporate_action_reports": "已結束年度的除權息表快取，單檔同步需要時才下載一次",
    "instruments": "追蹤標的清單",
    "users": "使用者",
    "user_sessions": "使用者登入",
    "api_keys": "API 金鑰",
    "watchlist_items": "自選股",
    "dividend_events": "由「股利與除權息公告」的收錄紀錄監看",
    "market_events": "由「重大訊息」的收錄紀錄監看",
    "market_risk_flags": "由「風險註記」的收錄紀錄監看",
    "playbook_days": "進出場建議每日的運算結果，不是收錄的資料",
    "playbook_trades": "進出場建議的記帳，不是收錄的資料",
    "playbook_stats": "進出場規則的歷史統計，運算結果",
    "playbook_holdings": "使用者的持有標記",
    "playbook_debates": "多空辯論的結果快取，不是收錄的資料",
}


def _tw(ready: time, lag: int = 0) -> Schedule:
    return Schedule("tw", ready=ready, lag_sessions=lag)


def _day(table: str, column: str = "trading_date", **kw) -> Measure:
    return Measure("day", table=table, column=column, **kw)


G_MARKET = "全市場行情與籌碼"
G_TRACKED = "追蹤標的"
G_VALUATION = "估值、持股、借券與當沖"
G_DERIV = "期貨與選擇權"
G_INTL = "國際連動"
G_FUND = "財報、營收與持股結構"
G_EVENTS = "公告與事件"
G_MEDIA = "新聞與輿情"
G_LIVE = "即時與運算"

EVENING = "每個交易日"

# Night-session futures that do not trade every night (measured: S&P 500 56 of 64 nights, SOX
# 62 of 64, while the same file carried the other series).
THIN_NIGHT = frozenset({"sox_night", "spx_night"})

_SPECS: tuple[DatasetSpec, ...] = (
    # --- whole-market prices and flows (TWSE / TPEx) ---------------------------------------
    DatasetSpec(
        "market_prices",
        "全市場股價日行情",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 19:00 後",
        _day("market_stock_daily"),
        _tw(time(19, 0)),
    ),
    DatasetSpec(
        "market_flows",
        "三大法人買賣超（全市場）",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}晚間 21:30 後",
        _day("market_stock_daily", nonzero="total_net"),
        _tw(time(21, 30)),
        note="算有買賣超數字的股票檔數；交易所還沒公布時存的是 0，不算",
    ),
    DatasetSpec(
        "market_margin",
        "融資融券餘額（全市場）",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}晚間 21:30 後",
        _day("market_stock_daily", nonzero="margin_balance"),
        _tw(time(21, 30)),
        note="算有融資餘額的股票檔數",
    ),
    DatasetSpec(
        "market_breadth",
        "大盤與櫃買市場統計",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 19:00 後",
        _day("market_observations_daily", distinct="market"),
        _tw(time(19, 0)),
        note="每天上市、上櫃各一筆",
    ),
    DatasetSpec(
        "index_daily",
        "大盤與櫃買指數收盤",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 19:00 後",
        _day("index_daily", distinct="market"),
        _tw(time(19, 0)),
        note="每天加權指數、櫃買指數各一筆",
        enabled=lambda s: s.sync_enabled and s.index_history_start is not None,
    ),
    DatasetSpec(
        "etf_daily",
        "ETF 日行情",
        G_MARKET,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 19:00 後",
        _day("etf_daily"),
        _tw(time(19, 0)),
    ),
    DatasetSpec(
        "factors",
        "全市場因子分數（運算）",
        G_MARKET,
        "由上列行情與籌碼算出",
        "daily",
        f"{EVENING}晚間 22:30 後",
        _day("market_factor_daily"),
        _tw(time(22, 30)),
    ),
    # --- tracked symbols ----------------------------------------------------------------------
    DatasetSpec(
        "tracked_bars",
        "追蹤標的還原日 K",
        G_TRACKED,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}晚間 22:30 後",
        _day("bars_daily", distinct="instrument_id"),
        _tw(time(22, 30)),
    ),
    DatasetSpec(
        "tracked_flows",
        "追蹤標的三大法人",
        G_TRACKED,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}晚間 22:30 後",
        _day("institutional_flows_daily", distinct="instrument_id"),
        _tw(time(22, 30)),
    ),
    # --- valuation, holdings, lending, day trading ------------------------------------------
    DatasetSpec(
        "valuation",
        "本益比、殖利率、股價淨值比",
        G_VALUATION,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 18:00 公布，19:00 後檢查",
        _day("valuation_daily"),
        _tw(time(19, 0)),
    ),
    DatasetSpec(
        "foreign_holding",
        "外資持股比例",
        G_VALUATION,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 21:00 公布，22:00 後檢查",
        _day("foreign_holding_daily"),
        _tw(time(22, 0)),
    ),
    DatasetSpec(
        "short_lending",
        "借券賣出與餘額",
        G_VALUATION,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING} 22:35 公布，23:30 後檢查",
        _day("short_lending_daily", distinct="symbol"),
        _tw(time(23, 30)),
    ),
    DatasetSpec(
        "day_trade",
        "當日沖銷交易",
        G_VALUATION,
        "證交所",
        "daily",
        "交易日後第 2 個交易日 23:00 公布",
        _day("day_trade_daily", distinct="symbol"),
        _tw(time(23, 30), lag=2),
        note="證交所在 T+2 才公布，所以最近兩天不會出現",
    ),
    # --- TAIFEX derivatives -------------------------------------------------------------------
    DatasetSpec(
        "futures_institutional",
        "期貨三大法人部位",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("futures_institutional_daily"),
        _tw(time(18, 0)),
    ),
    DatasetSpec(
        "options_institutional",
        "選擇權三大法人部位",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("options_institutional_daily"),
        _tw(time(18, 0)),
    ),
    DatasetSpec(
        "options_pc_ratio",
        "選擇權買賣權比",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("options_pc_ratio_daily"),
        _tw(time(18, 0)),
    ),
    DatasetSpec(
        "futures_large_traders",
        "期貨大額交易人部位",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("futures_large_traders_daily"),
        _tw(time(18, 0)),
    ),
    DatasetSpec(
        "stock_futures",
        "個股期貨",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("stock_futures_daily"),
        _tw(time(18, 0)),
    ),
    DatasetSpec(
        "options_oi_levels",
        "選擇權最大未平倉履約價",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("options_oi_levels_daily"),
        _tw(time(18, 0)),
        note="只收當天的檔案，漏掉就補不回來",
    ),
    DatasetSpec(
        "taifex_vix",
        "臺指選擇權波動率指數",
        G_DERIV,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("vix_daily"),
        _tw(time(18, 0)),
    ),
    # --- international linkage ----------------------------------------------------------------
    *(
        DatasetSpec(
            f"intl_{series}",
            name,
            G_INTL,
            "期交所（盤後交易時段）",
            "daily",
            f"{EVENING}清晨約 06:00 公布",
            _day("international_daily", "trade_date", where=(("series", series),)),
            Schedule("night", series=series),
            follows="intl_tx_night" if series in THIN_NIGHT else None,
            note=(
                "這個商品有些夜晚沒有成交，檔案裡就沒有這一筆；台指期夜盤有收到、這一筆沒有時"
                "不算漏收"
                if series in THIN_NIGHT
                else None
            ),
        )
        for series, name in (
            ("tx_night", "台指期夜盤"),
            ("tsmc_night", "台積電期貨夜盤"),
            ("sox_night", "費半期貨夜盤"),
            ("ndx_night", "那斯達克 100 期貨夜盤"),
            ("spx_night", "標普 500 期貨夜盤"),
            ("dji_night", "道瓊期貨夜盤"),
        )
    ),
    DatasetSpec(
        "intl_vix",
        "VIX 恐慌指數（美國前一交易日）",
        G_INTL,
        "Cboe",
        "daily",
        "美股收盤後約 12 小時",
        _day("international_daily", "trade_date", where=(("series", "vix"),)),
        Schedule("us", series="vix"),
    ),
    DatasetSpec(
        "intl_nasdaq100",
        "那斯達克 100（美國前一交易日）",
        G_INTL,
        "FRED",
        "daily",
        "美股收盤後約 24 小時內",
        _day("international_daily", "trade_date", where=(("series", "nasdaq100"),)),
        Schedule("us", series="nasdaq100"),
    ),
    DatasetSpec(
        "intl_sp500",
        "S&P 500（美國前一交易日）",
        G_INTL,
        "FRED",
        "daily",
        "美股收盤後約 36 小時內",
        _day("international_daily", "trade_date", where=(("series", "sp500"),)),
        Schedule("us", series="sp500"),
    ),
    DatasetSpec(
        "intl_usdtwd",
        "美元兌台幣",
        G_INTL,
        "期交所",
        "daily",
        f"{EVENING} 18:00 後",
        _day("international_daily", "trade_date", where=(("series", "usdtwd"),)),
        Schedule("fx"),
    ),
    # --- periodic: shareholding, revenue, financial statements --------------------------------
    DatasetSpec(
        "tdcc_shareholding",
        "集保戶股權分散表",
        G_FUND,
        "集保結算所",
        "weekly",
        "每週五的資料，週末公布",
        _day("shareholding_distribution_weekly", "data_date"),
        Schedule("weekly"),
    ),
    DatasetSpec(
        "monthly_revenue",
        "每月營收",
        G_FUND,
        "公開資訊觀測站",
        "monthly",
        "每月 10 日前（法定期限）",
        Measure("period", table="monthly_revenue", period_columns=("period",), distinct="symbol"),
        Schedule("monthly", deadline_day=10),
        note=(
            "各公司申報後陸續收到，時間記第一次看到的時刻；2027 年以前回補的歷史記法定期限。"
            "每月 13 日前最新一期只有已申報的公司"
        ),
    ),
    DatasetSpec(
        "quarterly_financials",
        "季報財務報表",
        G_FUND,
        "公開資訊觀測站",
        "quarterly",
        "法定期限：Q1 5/15、Q2 8/14、Q3 11/14、年報 3/31",
        Measure(
            "period",
            table="quarterly_financials",
            period_columns=("fiscal_year", "fiscal_quarter"),
            distinct="symbol",
        ),
        Schedule("quarterly"),
    ),
    DatasetSpec(
        "insider_holdings",
        "董監事持股與質押",
        G_FUND,
        "公開資訊觀測站",
        "monthly",
        "每月 15 日前",
        Measure(
            "period",
            table="insider_holdings_monthly",
            period_columns=("period",),
            distinct="symbol",
        ),
        Schedule("monthly", deadline_day=15),
    ),
    # --- announcements and events (judged by the collector's own records) -----------------------
    DatasetSpec(
        "material_events",
        "重大訊息",
        G_EVENTS,
        "公開資訊觀測站",
        "daily",
        f"{EVENING} 07:00 至 22:00 整點收錄",
        Measure("coverage", coverage=("official_events", "material"), statuses=("ok", "empty")),
        _tw(time(12, 0)),
        check_partial=False,
        note="算當天收錄成功的次數（公告為空也算收到），不是公告筆數",
    ),
    DatasetSpec(
        "ex_rights",
        "除權息預告",
        G_EVENTS,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}上午、下午各收錄一次",
        Measure("coverage", coverage=("official_events", "ex_rights"), statuses=("ok", "empty")),
        _tw(time(12, 0)),
        check_partial=False,
        note="算當天收錄成功的次數（名單為空也算收到）",
    ),
    DatasetSpec(
        "risk_flags",
        "處置、注意、全額交割等風險註記",
        G_EVENTS,
        "證交所、櫃買中心",
        "daily",
        f"{EVENING}上午、下午各收錄一次",
        Measure("coverage", coverage=("official_events", "risk_flags"), statuses=("ok", "empty")),
        _tw(time(12, 0)),
        check_partial=False,
        note="算當天收錄成功的次數（名單為空也算收到）",
    ),
    DatasetSpec(
        "dividends",
        "股利公告",
        G_EVENTS,
        "公開資訊觀測站",
        "every_day",
        "每天（含假日）上、下午各一次",
        Measure("coverage", coverage=("short_data", "dividend"), statuses=("ok", "empty")),
        Schedule("every_day", ready=time(18, 0)),
        check_partial=False,
        note="算當天收錄成功的次數（公告為空也算收到）",
    ),
    # --- news and crowd ---------------------------------------------------------------------------
    DatasetSpec(
        "news_feeds",
        "財經新聞 RSS",
        G_MEDIA,
        "中央社、自由時報、Yahoo 奇摩",
        "every_day",
        "每天（含假日）約每 30 分鐘",
        _day("news_feed_items", "available_at", timestamp=True),
        Schedule("every_day", ready=time(12, 0)),
        note="假日的篇數本來就比平日少，兩種日子各自比較",
    ),
    DatasetSpec(
        "news_search",
        "個股新聞搜尋",
        G_MEDIA,
        "Google 新聞 RSS",
        "every_day",
        "每天（含假日）10:20、15:40",
        Measure("coverage", coverage=("news_sync", "symbol_news")),
        Schedule("every_day", ready=time(16, 30)),
        check_partial=False,
        note="算當天成功搜尋的股票數",
    ),
    DatasetSpec(
        "ptt_stock",
        "PTT 股票板（群眾面）",
        G_MEDIA,
        "批踢踢實業坊",
        "every_day",
        "每天（含假日）09:40、13:50、18:10、22:30",
        _day("social_runs", "started_at", timestamp=True, where=(("ok", True),)),
        Schedule("every_day", ready=time(12, 0)),
        check_partial=False,
        note="算當天成功執行的次數（被擋、失敗的不算）",
    ),
    # --- live ---------------------------------------------------------------------------
    DatasetSpec(
        "minute_bars",
        "分鐘線",
        G_LIVE,
        "券商即時報價",
        "daily",
        f"{EVENING}收盤後 14:30 後",
        _day("minute_bars", "minute", timestamp=True, settles=True),
        _tw(time(14, 30)),
    ),
)

# The settings flag(s) that switch each collector on (see ``workers/sync.py``, ``ingest.py``).
_NIGHT = {
    f"intl_{name}"
    for name in ("tx_night", "tsmc_night", "sox_night", "ndx_night", "spx_night", "dji_night")
}
_DERIVATIVES = {
    "futures_institutional",
    "options_institutional",
    "options_pc_ratio",
    "futures_large_traders",
    "stock_futures",
    "options_oi_levels",
    "taifex_vix",
}
_FLAGS: dict[str, Callable[[Settings], bool]] = {
    **{key: (lambda s: s.sync_enabled and s.derivatives_enabled) for key in _DERIVATIVES},
    **{
        key: (
            lambda s: s.sync_enabled and s.international_enabled and s.international_night_enabled
        )
        for key in _NIGHT
    },
    "intl_vix": lambda s: (
        s.sync_enabled and s.international_enabled and s.international_vix_enabled
    ),
    "intl_nasdaq100": lambda s: (
        s.sync_enabled and s.international_enabled and s.international_fred_enabled
    ),
    "intl_sp500": lambda s: (
        s.sync_enabled and s.international_enabled and s.international_fred_enabled
    ),
    "intl_usdtwd": lambda s: (
        s.sync_enabled and s.international_enabled and s.international_fx_enabled
    ),
    "valuation": lambda s: s.sync_enabled and s.fundamentals_valuation_enabled,
    "foreign_holding": lambda s: s.sync_enabled and s.holders_foreign_enabled,
    "tdcc_shareholding": lambda s: s.sync_enabled and s.holders_tdcc_enabled,
    "short_lending": lambda s: s.sync_enabled and s.short_data_sbl_enabled,
    "day_trade": lambda s: s.sync_enabled and s.short_data_daytrade_enabled,
    "insider_holdings": lambda s: s.sync_enabled and s.short_data_insider_enabled,
    "dividends": lambda s: s.sync_enabled and s.short_data_dividend_enabled,
    "monthly_revenue": lambda s: (
        s.sync_enabled
        and (
            s.fundamentals_revenue_history_enabled
            or s.fundamentals_revenue_early_enabled
            or s.official_events_enabled
        )
    ),
    "quarterly_financials": lambda s: s.sync_enabled and s.fundamentals_financials_enabled,
    "material_events": lambda s: s.sync_enabled and s.official_events_enabled,
    "ex_rights": lambda s: s.sync_enabled and s.official_events_enabled,
    "risk_flags": lambda s: s.sync_enabled and s.official_events_enabled,
    "news_feeds": lambda s: s.news_sync_enabled and s.news_feed_enabled,
    "news_search": lambda s: s.news_sync_enabled,
    "ptt_stock": lambda s: s.social_ptt_enabled,
    "minute_bars": lambda s: s.quotes_enabled,
}
_ALWAYS_WITH_SYNC = (
    "market_prices",
    "market_flows",
    "market_margin",
    "market_breadth",
    "etf_daily",
    "factors",
    "tracked_bars",
    "tracked_flows",
)
DATASETS: tuple[DatasetSpec, ...] = tuple(
    replace(
        spec,
        enabled=_FLAGS.get(spec.key)
        or ((lambda s: s.sync_enabled) if spec.key in _ALWAYS_WITH_SYNC else None),
    )
    for spec in _SPECS
)
BY_KEY: dict[str, DatasetSpec] = {spec.key: spec for spec in DATASETS}


def disabled_keys(settings: Settings) -> frozenset[str]:
    """Keys of the datasets whose collector is switched off in ``settings``."""
    return frozenset(
        spec.key for spec in DATASETS if spec.enabled is not None and not spec.enabled(settings)
    )


GROUPS: tuple[str, ...] = tuple(dict.fromkeys(spec.group for spec in DATASETS))
