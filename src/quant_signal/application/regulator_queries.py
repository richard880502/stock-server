"""Read side of the regulator notices: a point-in-time list and daily counts per kind.

Display and counting only (see ``application/regulator_feeds.py``). As of a past date only
what this system already held then is shown, so the history starts on the day the feeds were
first read; the page says so.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_signal.application.regulator_ports import RegulatorRepository
from quant_signal.domain.regulator import (
    KIND_LABELS,
    KINDS,
    RegulatorDailyCounts,
    RegulatorDay,
    RegulatorNotice,
    RegulatorNoticeOut,
    RegulatorNoticePage,
)

TAIPEI = ZoneInfo("Asia/Taipei")
MAX_DAYS = 366
NOTICE_HISTORY = (
    "金管會官方 RSS 自本系統開始讀取的那一天起累積；之前已公布的公告不會出現在過去的日期。"
)
NOTICE_EMPTY = "這個條件下目前沒有收錄到公告。"


def as_of_cutoff(as_of: date) -> datetime:
    """Everything this system held by the end of ``as_of`` (Taipei time)."""
    return datetime.combine(as_of, time.max, TAIPEI)


def symbol_variants(raw: str) -> list[str]:
    """``2330`` can be listed (``2330.TW``) or OTC (``2330.TWO``); a full symbol is exact."""
    symbol = raw.strip().upper()
    return [symbol] if "." in symbol else [f"{symbol}.TW", f"{symbol}.TWO"]


def notice_out(notice: RegulatorNotice) -> RegulatorNoticeOut:
    return RegulatorNoticeOut(
        id=f"{notice.kind}:{notice.external_id}",
        kind=notice.kind,
        kind_label=KIND_LABELS[notice.kind],
        title=notice.title,
        url=notice.url,
        published_on=notice.published_on,
        first_seen_at=notice.first_seen_at,
        symbols=list(notice.symbols),
    )


class RegulatorService:
    def __init__(self, repository: RegulatorRepository) -> None:
        self.repository = repository

    async def notices(
        self,
        *,
        as_of: date,
        kind: str | None = None,
        symbol: str | None = None,
        start: date | None = None,
        end: date | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RegulatorNoticePage:
        cutoff = as_of_cutoff(as_of)
        rows, total = await self.repository.list_regulator_notices(
            as_of=as_of,
            cutoff=cutoff,
            kind=kind,
            symbols=symbol_variants(symbol) if symbol else None,
            start=start,
            end=end,
            limit=limit,
            offset=offset,
        )
        first, last = await self.repository.regulator_extent(cutoff)
        coverage = first.astimezone(TAIPEI).date() if first else None
        notice = None
        if coverage is None or (start is not None and coverage > start):
            notice = NOTICE_HISTORY
        elif not rows:
            notice = NOTICE_EMPTY
        return RegulatorNoticePage(
            as_of=as_of,
            total=total,
            limit=limit,
            offset=offset,
            items=[notice_out(row) for row in rows],
            data_through=last,
            coverage_from=coverage,
            notice=notice,
        )

    async def daily(
        self,
        *,
        as_of: date,
        start: date | None = None,
        end: date | None = None,
        kind: str | None = None,
    ) -> RegulatorDailyCounts:
        last = min(end or as_of, as_of)
        first_day = start or last - timedelta(days=29)
        if first_day > last:
            first_day = last
        if (last - first_day).days >= MAX_DAYS:
            first_day = last - timedelta(days=MAX_DAYS - 1)
        cutoff = as_of_cutoff(as_of)
        counts = await self.repository.regulator_daily_counts(
            as_of=as_of, cutoff=cutoff, start=first_day, end=last, kind=kind
        )
        by_day: dict[date, RegulatorDay] = {}
        day = first_day
        while day <= last:
            by_day[day] = RegulatorDay(date=day)
            day += timedelta(days=1)
        totals = {name: 0 for name in KINDS}
        for published, name, count in counts:
            row = by_day.get(published)
            if row is None or name not in totals:
                continue
            setattr(row, name, count)
            row.total += count
            totals[name] += count
        first, latest = await self.repository.regulator_extent(cutoff)
        coverage = first.astimezone(TAIPEI).date() if first else None
        return RegulatorDailyCounts(
            as_of=as_of,
            start=first_day,
            end=last,
            days=list(by_day.values()),
            totals=totals,
            data_through=latest,
            coverage_from=coverage,
            notice=NOTICE_HISTORY if coverage is None or coverage > first_day else None,
        )
