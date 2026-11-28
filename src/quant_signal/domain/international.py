"""Domain rows and read models for the international linkage data (國際連動資料).

The overnight numbers that move Taiwan's open: the TAIFEX after-hours (night) session of the
TX index future, the previous US session's closes, and the USD/TWD reference rate. All of
them are tidy ``(series, trade_date)`` rows in one long table; ``trade_date`` is the date
the value refers to *in its own market* (US session date for US data, the Taipei trading
date the night session is booked under for TX).

Prices and rates are ``Decimal``; the read models expose plain floats for JSON.
"""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

SeriesKey = Literal[
    "tx_night",
    "tsmc_night",
    "sox_night",
    "ndx_night",
    "spx_night",
    "dji_night",
    "nasdaq100",
    "sp500",
    "vix",
    "usdtwd",
    "tsm_adr",
]

# TAIFEX night-session series (front month, 盤後 row): all published right after 05:00.
NIGHT_SERIES: tuple[str, ...] = (
    "tx_night",
    "tsmc_night",
    "sox_night",
    "ndx_night",
    "spx_night",
    "dji_night",
)

# Display order; ``tsm_adr`` has no source yet (see ``UNAVAILABLE``).
SERIES_ORDER: tuple[str, ...] = (
    *NIGHT_SERIES,
    "vix",
    "nasdaq100",
    "sp500",
    "tsm_adr",
    "usdtwd",
)

SERIES_LABELS = {
    "tx_night": "台指期夜盤",
    "tsmc_night": "台積電期貨夜盤",
    "sox_night": "費半期貨夜盤（期交所）",
    "ndx_night": "那斯達克100期貨夜盤（期交所）",
    "spx_night": "標普500期貨夜盤（期交所）",
    "dji_night": "道瓊期貨夜盤（期交所）",
    "vix": "VIX 恐慌指數（前一交易日收盤）",
    "nasdaq100": "那斯達克 100（前一交易日收盤）",
    "sp500": "S&P 500（前一交易日收盤）",
    "tsm_adr": "台積電 ADR",
    "usdtwd": "美元/台幣",
}
SERIES_UNITS = {
    "tx_night": "點",
    "tsmc_night": "台幣",
    "sox_night": "點",
    "ndx_night": "點",
    "spx_night": "點",
    "dji_night": "點",
    "nasdaq100": "點",
    "sp500": "點",
    "vix": "點",
    "tsm_adr": "美元",
    "usdtwd": "台幣/美元",
}

# Series that exist in the model but have no reliable key-less source; listed so a missing
# value is explained, never silently dropped (and never invented).
UNAVAILABLE: dict[str, str] = {
    "sox": "費城半導體指數本身：沒有穩定且免金鑰的官方來源，未收錄；"
    "期交所的費半期貨夜盤是開盤前的替代參考。",
    "tsm_adr": "台積電 ADR（TSM）：沒有穩定且免金鑰的官方來源，未收錄，因此不計算 ADR 溢價；"
    "台積電期貨夜盤是開盤前的替代參考。",
}


class InternationalPoint(BaseModel):
    """One value of one series on one trade date (published rows are final)."""

    model_config = ConfigDict(frozen=True)

    series: str
    trade_date: Date
    close: Decimal
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    # TX night session only: the previous day session's 結算價 the exchange measures the
    # change from (close - the published 漲跌價), the traded contract month, and its volume.
    reference_price: Decimal | None = None
    contract: str | None = None
    volume: int | None = None
    source: str
    available_at: datetime

    @model_validator(mode="after")
    def _check_aware(self) -> InternationalPoint:
        if self.available_at.tzinfo is None:
            raise ValueError("available_at must be timezone-aware")
        return self


class SeriesPoint(BaseModel):
    date: Date
    value: float


class InternationalSeries(BaseModel):
    """The latest value of one series visible at ``as_of`` plus a short history."""

    key: str
    label: str
    unit: str
    value: float | None = None
    change: float | None = None
    change_pct: float | None = None
    # The date the value refers to (US session date / Taipei trading date) and when this
    # system could first know it.
    date: Date | None = None
    available_at: datetime | None = None
    stale: bool = False
    source: str | None = None
    # Night sessions only: the previous day session's settlement the change is measured from.
    reference_price: float | None = None
    contract: str | None = None
    volume: int | None = None
    high: float | None = None
    low: float | None = None
    # Night-session volume (contracts) below the configured threshold: the price is indicative.
    thin: bool = False
    # A night series whose front month did not trade on the night the other night series
    # have: no value (never the previous night's), ``date`` is that night.
    no_trade: bool = False
    # 台積電期貨夜盤 only: night close / the previous 2330 official close - 1, in percent.
    vs_spot_pct: float | None = None
    spot_close: float | None = None
    spot_date: Date | None = None
    history: list[SeriesPoint] = []


class TsmAdrPremium(BaseModel):
    """TSM ADR vs 2330: ``(adr_usd x usdtwd / 5) / close_2330 - 1`` in percent."""

    premium_pct: float
    adr_usd: float
    adr_date: Date
    usdtwd: float
    usdtwd_date: Date
    close_2330: float
    close_2330_date: Date
    shares_per_adr: int = 5


class InternationalLinkage(BaseModel):
    as_of: Date
    series: list[InternationalSeries]
    tsm_adr_premium: TsmAdrPremium | None = None
    # Sources that are switched off or have not delivered a value yet.
    notice: list[str] = []
    notes: list[str] = []
