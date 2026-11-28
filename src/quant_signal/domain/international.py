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

SeriesKey = Literal["tx_night", "nasdaq100", "sp500", "vix", "usdtwd", "tsm_adr"]

# Display order of the series; ``tsm_adr`` has no source yet (see ``UNAVAILABLE``).
SERIES_ORDER: tuple[str, ...] = ("tx_night", "nasdaq100", "sp500", "vix", "tsm_adr", "usdtwd")

SERIES_LABELS = {
    "tx_night": "台指期夜盤",
    "nasdaq100": "那斯達克 100",
    "sp500": "S&P 500",
    "vix": "VIX 恐慌指數",
    "tsm_adr": "台積電 ADR",
    "usdtwd": "美元/台幣",
}
SERIES_UNITS = {
    "tx_night": "點",
    "nasdaq100": "點",
    "sp500": "點",
    "vix": "點",
    "tsm_adr": "美元",
    "usdtwd": "台幣/美元",
}

# Series that exist in the model but have no reliable key-less source; listed so a missing
# value is explained, never silently dropped (and never invented).
UNAVAILABLE: dict[str, str] = {
    "sox": "費城半導體指數：沒有穩定且免金鑰的官方來源，未收錄。",
    "tsm_adr": "台積電 ADR（TSM）：沒有穩定且免金鑰的官方來源，未收錄，因此不計算 ADR 溢價。",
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
    # TX night session only.
    reference_price: float | None = None
    contract: str | None = None
    volume: int | None = None
    high: float | None = None
    low: float | None = None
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
