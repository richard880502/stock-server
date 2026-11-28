"""Read service for the international linkage data (point-in-time through ``available_at``)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from quant_signal.application.international_data import expected_date
from quant_signal.application.official_queries import as_of_cutoff
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.international import (
    SERIES_LABELS,
    SERIES_ORDER,
    SERIES_UNITS,
    UNAVAILABLE,
    InternationalLinkage,
    InternationalPoint,
    InternationalSeries,
    SeriesPoint,
    TsmAdrPremium,
)
from quant_signal.quant.international import SHARES_PER_ADR, adr_premium_pct, change_and_pct

HISTORY_POINTS = 20
COLLECTED = ("tx_night", "nasdaq100", "sp500", "vix", "usdtwd")  # series with a source today

NOTES = [
    "資料日是該筆資料所屬的交易日（美股為美東交易日，夜盤為其歸屬的台灣交易日），不是抓取日；"
    "美股收盤在台北隔日清晨，但免金鑰來源的公布時間較晚（Cboe 約 8 小時、FRED 那斯達克約 11 小時、"
    "S&P 500 超過 21 小時），因此多半在台股開盤後才取得。",
    "台指期夜盤為近月 TX 的盤後交易時段（15:00 至次日 05:00），漲跌自前一日日盤結算價起算。",
    "美元/台幣為期交所每日收盤時點公告的參考匯率（用於盤後洗價），與中央銀行公告的收盤匯率不同。",
    "台積電 ADR 溢價＝(ADR 美元價 × 美元/台幣 ÷ 5) ÷ 2330 前一收盤價 − 1（1 ADR＝5 股普通股）。",
    "stale 表示資料日落後於預期：該序列最近一個應已公布的交易日仍沒有資料。",
]


def _series_of(
    key: str, points: list[InternationalPoint], at: datetime, history: int
) -> InternationalSeries:
    latest = points[-1]
    previous = points[-2] if len(points) > 1 else None
    base = latest.reference_price
    if base is None and previous is not None:
        base = previous.close
    change, change_pct = change_and_pct(latest.close, base)
    expected = expected_date(key, at)
    return InternationalSeries(
        key=key,
        label=SERIES_LABELS[key],
        unit=SERIES_UNITS[key],
        value=float(latest.close),
        change=change,
        change_pct=change_pct,
        date=latest.trade_date,
        available_at=latest.available_at,
        stale=expected is not None and latest.trade_date < expected,
        source=latest.source,
        reference_price=float(latest.reference_price) if latest.reference_price else None,
        contract=latest.contract,
        volume=latest.volume,
        high=float(latest.high) if latest.high is not None else None,
        low=float(latest.low) if latest.low is not None else None,
        history=[SeriesPoint(date=p.trade_date, value=float(p.close)) for p in points[-history:]],
    )


class InternationalService:
    def __init__(self, repository: QuantRepository, *, disabled: set[str] | None = None) -> None:
        self.repository = repository
        self.disabled = disabled or set()

    async def get(
        self, *, as_of: date, now: datetime | None = None, history: int = HISTORY_POINTS
    ) -> InternationalLinkage:
        cutoff = as_of_cutoff(as_of)
        # "stale" is judged at the as-of moment, but never in the future.
        at = min(cutoff, (now or datetime.now(UTC)))
        grouped = await self.repository.international_points(cutoff, history + 1)
        series = [
            _series_of(key, grouped[key], at, history) for key in SERIES_ORDER if grouped.get(key)
        ]
        premium = await self._tsm_premium(grouped, cutoff)
        notice = [
            f"{SERIES_LABELS[key]}：來源已停用。" for key in COLLECTED if key in self.disabled
        ]
        notice += [
            f"{SERIES_LABELS[key]}：尚無資料（尚未抓取或 as_of 太早）。"
            for key in COLLECTED
            if key not in self.disabled and not grouped.get(key)
        ]
        notice += [text for key, text in UNAVAILABLE.items() if not grouped.get(key)]
        return InternationalLinkage(
            as_of=as_of, series=series, tsm_adr_premium=premium, notice=notice, notes=NOTES
        )

    async def _tsm_premium(
        self, grouped: dict[str, list[InternationalPoint]], cutoff: datetime
    ) -> TsmAdrPremium | None:
        """ADR premium; needs the ADR, USD/TWD and 2330's close on or before the ADR's date."""
        adr = (grouped.get("tsm_adr") or [None])[-1]
        if adr is None:
            return None
        rates = [p for p in grouped.get("usdtwd", []) if p.trade_date <= adr.trade_date]
        if not rates:
            return None
        rate = rates[-1]
        closes = await self.repository.stock_spot_closes(
            "2330.TW", adr.trade_date - timedelta(days=10), min(adr.trade_date, cutoff.date())
        )
        if not closes:
            return None
        close_date = max(closes)
        premium = adr_premium_pct(adr.close, rate.close, Decimal(str(closes[close_date])))
        if premium is None:
            return None
        return TsmAdrPremium(
            premium_pct=premium,
            adr_usd=float(adr.close),
            adr_date=adr.trade_date,
            usdtwd=float(rate.close),
            usdtwd_date=rate.trade_date,
            close_2330=closes[close_date],
            close_2330_date=close_date,
            shares_per_adr=SHARES_PER_ADR,
        )
