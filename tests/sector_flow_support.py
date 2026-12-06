"""Shared fixture for the weekly sector flow tests (in-memory and Postgres).

Nine ISO weeks of sessions (Mon 2026-10-05 .. Wed 2026-12-02) on the real Taiwan calendar:
the week of 2026-10-05 has no Friday (10-09 holiday), the week of 2026-10-26 no Monday, and
the last week (from 2026-11-30) has only Monday to Wednesday so far. Prices move 1% a day
for the semiconductor names and stay flat elsewhere, so every weekly number can be computed by hand.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from quant_signal.domain.models import (
    MarketIndustry,
    MarketStockDay,
    ShareholdingDistribution,
)

FIRST = date(2026, 10, 5)
LAST = date(2026, 12, 2)
HOLIDAYS = {date(2026, 10, 9), date(2026, 10, 26)}
# Wednesday 2026-12-02, 20:00 Taipei: the day's rows are released (they come at 18:00).
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def sessions(shift: timedelta = timedelta(0)) -> list[date]:
    """The session dates, optionally moved by a whole number of weeks (weekdays stay put)."""
    days = []
    cursor = FIRST
    while cursor <= LAST:
        if cursor.weekday() < 5 and cursor not in HOLIDAYS:
            days.append(cursor + shift)
        cursor += timedelta(days=1)
    return days


def calendar(shift: timedelta = timedelta(0)):
    """A session calendar for fixture dates moved by ``shift`` (weekdays except the holidays)."""
    holidays = {day + shift for day in HOLIDAYS}
    return lambda day: day.weekday() < 5 and day not in holidays


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


# symbol -> (industry code, industry name, daily return, turnover). Every group has three
# stocks, so none is "too small"; stocks of one group trade alike, so none dominates it.
STOCKS = {
    "2330.TW": ("24", "半導體業", 0.01, 2e9),
    "2454.TW": ("24", "半導體業", 0.01, 1e9),
    "2303.TW": ("24", "半導體業", 0.01, 1e9),
    "2501.TW": ("14", "建材營造", 0.0, 1e9),
    "2504.TWO": ("14", "建材營造", 0.0, 1e9),
    "2542.TW": ("14", "建材營造", 0.0, 1e9),
    "1101.TW": ("01", "水泥工業", 0.0, 2e8),
    "1102.TW": ("01", "水泥工業", 0.0, 2e8),
    "1103.TW": ("01", "水泥工業", 0.0, 1e8),
    "9999.TW": ("", "", 0.0, 1e8),  # no industry
}
DAILY_MARKET_TURNOVER = sum(item[3] for item in STOCKS.values())
FIRST_MONDAY = monday_of(FIRST)


def net_shares(symbol: str, day: date) -> int | None:
    """Semis buy every day, construction sells every day, cement buys for four weeks, then sells."""
    week = (monday_of(day) - FIRST_MONDAY).days // 7
    code = STOCKS[symbol][0]
    if code == "24":
        return 1_000_000
    if code == "14":
        return -500_000
    if code == "01":
        return 400_000 if week < 4 else -400_000
    return None  # the unclassified name has no institutional report


def stock_rows(
    *,
    published_after: dict[date, datetime] | None = None,
    shift: timedelta = timedelta(0),
    prefix: str = "",
) -> list[MarketStockDay]:
    """Daily rows. ``prefix`` and ``shift`` move them away from real data (Postgres test)."""
    rows: list[MarketStockDay] = []
    days = sessions()
    for base, (_, _, daily, turnover) in STOCKS.items():
        symbol = prefix + base
        previous = 100.0
        for original in days:
            day = original + shift
            close = previous * (1 + daily)
            net = net_shares(base, original)
            available = datetime.combine(day, time(10), tzinfo=UTC)
            if published_after and original in published_after:
                available = published_after[original]
            rows.append(
                MarketStockDay(
                    symbol=symbol,
                    name=f"N{symbol[:4]}",
                    market="TWO" if symbol.endswith(".TWO") else "TW",
                    trading_date=day,
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=1_000_000,
                    turnover_value=turnover,
                    change=close - previous,
                    foreign_net=net,
                    trust_net=net // 2 if net is not None else None,
                    dealer_net=net // 4 if net is not None else None,
                    total_net=(net + net // 2 + net // 4) if net is not None else None,
                    available_at=available,
                    source="tpex_official" if symbol.endswith(".TWO") else "twse_official",
                )
            )
            previous = close
    return rows


def industries(prefix: str = "") -> list[MarketIndustry]:
    return [
        MarketIndustry(
            symbol=prefix + symbol,
            market="TWO" if symbol.endswith(".TWO") else "TW",
            industry_code=code,
            industry_name=name,
            source="twse_openapi",
            available_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        for symbol, (code, name, _, _) in STOCKS.items()
        if code
    ]


def holdings(shift: timedelta = timedelta(0), prefix: str = "") -> list[ShareholdingDistribution]:
    """Two weekly observations: semis' large-holder share rises 1 point, construction falls 2."""
    rows = []
    for symbol, first, second in (
        ("2330.TW", 80.0, 81.0),
        ("2454.TW", 50.0, 51.0),
        ("2303.TW", 60.0, 61.0),
        ("2501.TW", 40.0, 38.0),
        ("2504.TWO", 30.0, 28.0),
        ("2542.TW", 20.0, 18.0),
    ):
        weeks = ((date(2026, 11, 20), first), (date(2026, 11, 27), second))
        for original, pct in weeks:
            data_date = original + shift
            rows.append(
                ShareholdingDistribution(
                    symbol=prefix + symbol,
                    data_date=data_date,
                    total_holders=1000,
                    total_shares=1_000_000_000,
                    holders_ge400=10,
                    pct_ge400=pct,
                    holders_ge1000=5,
                    pct_ge1000=pct / 2,
                    retail_holders=900,
                    retail_pct=10.0,
                    source="tdcc",
                    available_at=datetime.combine(data_date, time(10), tzinfo=UTC),
                    tiers=[],
                )
            )
    return rows
