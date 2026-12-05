"""Shared seed of the timeline tests: one company, a market around it, one announcement a
news item preceded by 30 hours, and later coverage. Dates are far in the future so the
Postgres test never meets real rows in the market-average query."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from quant_signal.domain.media import FeedNewsItem
from quant_signal.domain.models import MarketEvent, MarketStockDay
from quant_signal.domain.social import SocialPost

TAIPEI = ZoneInfo("Asia/Taipei")
MONDAY = date(2031, 3, 3)  # a Monday; the sessions run MONDAY .. MONDAY + 19 weekdays
SYMBOL = "ZZTL01.TW"
NAME = "測試公司"
OTHERS = ("ZZTL02.TW", "ZZTL03.TW")


def at(day_offset: int, hour: int, minute: int = 0) -> datetime:
    """Taipei wall time ``day_offset`` calendar days after MONDAY, as UTC."""
    day = MONDAY + timedelta(days=day_offset)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI).astimezone(UTC)


def sessions() -> list[date]:
    days = [MONDAY + timedelta(days=n) for n in range(28)]
    return [d for d in days if d.weekday() < 5]


def price_rows() -> list[MarketStockDay]:
    """SYMBOL jumps +10% on MONDAY + 1 day (Tuesday) and is flat otherwise; the two others
    never move, so the market average is a third of SYMBOL's move that day."""
    rows = []
    for index, day in enumerate(sessions()):
        stamp = datetime(day.year, day.month, day.day, 10, tzinfo=UTC)  # 18:00 Taipei
        for symbol in (SYMBOL, *OTHERS):
            jump = symbol == SYMBOL and index == 1
            after = symbol == SYMBOL and index >= 1
            close = 110.0 if after else 100.0
            rows.append(
                MarketStockDay(
                    symbol=symbol,
                    name=NAME if symbol == SYMBOL else "其他",
                    market="TW",
                    trading_date=day,
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=1000,
                    turnover_value=1e5,
                    change=10.0 if jump else 0.0,
                    available_at=stamp,
                    source="test",
                )
            )
    return rows


def material(key: str, title: str, announced: datetime, *, seen_after_hours: float = 1.0):
    return MarketEvent(
        symbol=SYMBOL,
        kind="material",
        external_key=key,
        announced_at=announced,
        title=title,
        clause="第51款",
        source="twse_material",
        available_at=announced + timedelta(hours=seen_after_hours),
    )


def feed(n: int, headline: str, published: datetime, *, seen_after_hours: float = 0.5):
    return FeedNewsItem(
        symbol=SYMBOL,
        headline=headline,
        headline_hash=f"zztl{n:04d}",
        url=f"https://zz.test/tl/{n}",
        source="rss:zz.test",
        published_at=published,
        available_at=published + timedelta(hours=seen_after_hours),
    )


def events() -> list[MarketEvent]:
    return [
        # Tue 16:00 Taipei, after the close: its session is Wednesday
        material("e1", "公告本公司董事會決議買回庫藏股", at(1, 16)),
        # Fri 09:30: a revenue announcement nobody reported on
        material("e2", "公告本公司115年2月份自結合併營收", at(4, 9, 30)),
    ]


def media() -> list[FeedNewsItem]:
    return [
        # Mon 10:00 = 30 hours before the buyback announcement: first, by a day and a bit
        feed(1, f"{NAME}傳啟動庫藏股護盤 預計買回1500張", at(0, 10)),
        # Wed 09:00: after the announcement, same thing
        feed(2, f"{NAME}庫藏股今天開始買進", at(2, 9)),
        # Wed 11:00: about the company, not about an announcement
        feed(3, f"{NAME}新廠動土 明年量產", at(2, 11)),
        # Thu 11:00: an ETF round-up that mentions a buyback word; not linked
        feed(4, f"{NAME}入列00878 ETF換股名單 買回庫藏股公司一覽", at(3, 11)),
        # Sat 10:00: weekend, its session is the following Monday
        feed(5, f"{NAME}2月營收創同期新高", at(5, 10)),
    ]


def posts() -> list[SocialPost]:
    stamp = at(1, 12)
    return [
        SocialPost(
            post_id=f"zztl{n}",
            title=f"[標的] {NAME}",
            is_reply=reply,
            posted_at=stamp,
            post_date=(MONDAY + timedelta(days=1)),
            symbols=[SYMBOL],
            first_seen_at=stamp,
            available_at=stamp,
            last_checked_at=stamp,
        )
        for n, reply in ((1, False), (2, False), (3, True))
    ]
