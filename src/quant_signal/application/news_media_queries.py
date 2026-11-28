"""Read side of the media layer: per-stock and market-wide attention and tone, as of a date.

Everything is read from ``news_daily`` revisions known before the end of the as-of day (Taipei)
and from raw headlines held by then (``available_at`` / ``classified_at`` cutoffs), so a
headline fetched tomorrow never changes yesterday's view. Attention is the stock's own
count against its own trailing 20 trading days; tone is the balance of classified
headlines. Both are context, never a signal.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from quant_signal.application.news_feeds import TAIPEI, display_source, resolve_feeds
from quant_signal.application.news_matching import clean_text
from quant_signal.application.news_media import day_start
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.media import (
    HEADLINE_MAX_CHARS,
    FeedHealth,
    MarketMedia,
    MarketMediaRow,
    MediaHeadline,
    MediaHistoryPoint,
    MediaRawRow,
    MediaToday,
    MediaTone,
    MediaWindow,
    NewsDaily,
    StockMedia,
)
from quant_signal.domain.models import taipei_day_end
from quant_signal.quant.media_attention import BASELINE_TRADING_DAYS, attention, tone
from quant_signal.settings import Settings, get_settings

WINDOW_DAYS = 7
HEADLINE_LIMIT = 8
COVERAGE_DAYS = 30
MAX_LIMIT = 50
# A day with fewer headlines than this across the whole market is still filling up.
THIN_MARKET_DAY = 30

NOTICE_NONE = "目前追蹤的新聞來源尚未報導這檔股票；沒有紀錄不代表沒有新聞。"
NOTICE_BASELINE = "媒體資料累積不足 5 個交易日，關注度暫不判斷。"
NOTICE_MARKET_EMPTY = "尚無媒體資料：新聞來源剛啟用或資料仍在累積。"
NOTICE_THIN_DAY = "當日報導量尚少，排行僅供參考。"


def _keys(rows: Iterable[NewsDaily]) -> set[str]:
    return {key for row in rows for key in row.source_keys.split(",") if key}


def _window_total(rows: list[NewsDaily], days: int) -> MediaWindow:
    return MediaWindow(
        days=days,
        count=sum(r.count for r in rows),
        sources=len(_keys(rows)),
        bullish=sum(r.bullish for r in rows),
        neutral=sum(r.neutral for r in rows),
        bearish=sum(r.bearish for r in rows),
        unclassified=sum(r.unclassified for r in rows),
    )


def _utc(moment: datetime | None) -> datetime | None:
    return moment.astimezone(UTC) if moment is not None else None


class MediaService:
    def __init__(self, repository: QuantRepository, settings: Settings | None = None) -> None:
        self.repository = repository
        self.settings = settings or get_settings()

    async def _baseline_days(self, as_of: date) -> list[date]:
        """The trailing 20 trading days before ``as_of`` (weekdays when no calendar yet)."""
        dates = await self.repository.list_market_trading_dates(
            None, as_of=as_of, limit=BASELINE_TRADING_DAYS + 5
        )
        days = sorted(d for d in dates if d < as_of)[-BASELINE_TRADING_DAYS:]
        # Before the price calendar reaches back 20 sessions, weekdays stand in for the rest.
        cursor = (days[0] if days else as_of) - timedelta(days=1)
        filler: list[date] = []
        while len(days) + len(filler) < BASELINE_TRADING_DAYS and (as_of - cursor).days <= 45:
            if cursor.weekday() < 5:
                filler.append(cursor)
            cursor -= timedelta(days=1)
        return sorted(filler) + days

    @staticmethod
    def _baseline_counts(
        days: list[date], by_day: dict[date, int], collected: set[date]
    ) -> list[int]:
        """Daily counts of the baseline days this system was collecting (a quiet day is a 0,
        a day before collection began is missing and does not count)."""
        return [by_day.get(day, 0) for day in days if day in collected]

    # --- one stock ---------------------------------------------------------------------

    async def stock(self, symbol: str, *, as_of: date, days: int = 30) -> StockMedia:
        symbol = symbol.strip().upper()
        days = max(1, min(days, 90))
        cutoff = taipei_day_end(as_of)
        baseline_days = await self._baseline_days(as_of)
        first = min(
            baseline_days[0] if baseline_days else as_of,
            as_of - timedelta(days=max(days, WINDOW_DAYS) - 1),
        )
        rows = await self.repository.news_daily_as_of(first, as_of, cutoff, [symbol])
        collected = set(await self.repository.news_daily_collection_days(first, as_of, cutoff))
        by_day = {r.day: r for r in rows}
        base = attention(
            by_day[as_of].count if as_of in by_day else 0,
            self._baseline_counts(
                baseline_days, {d: r.count for d, r in by_day.items()}, collected
            ),
        )
        today_row = by_day.get(as_of)
        window_rows = [r for r in rows if as_of - timedelta(days=WINDOW_DAYS - 1) <= r.day <= as_of]
        window = _window_total(window_rows, WINDOW_DAYS)
        balance, label, sample = tone(window.bullish, window.bearish, window.neutral)
        raw = await self.repository.media_raw_rows(
            start=day_start(as_of - timedelta(days=COVERAGE_DAYS - 1)),
            end=cutoff,
            symbols=[symbol],
            known_before=cutoff,
        )
        # Raw headlines are deleted after the retention; the aggregates outlive them, so
        # coverage falls back to the publishers recorded in the daily rows.
        publishers = [r.source for r in raw] or sorted(_keys(r for r in rows if r.count > 0))
        coverage = "none"
        if any(source.startswith("rss:") for source in publishers):
            coverage = "feeds"
        elif publishers:
            coverage = "search"
        notice = None
        if coverage == "none":
            notice = NOTICE_NONE
        elif base.level == "unknown":
            notice = NOTICE_BASELINE
        history = []
        for offset in range(days):
            day = as_of - timedelta(days=days - 1 - offset)
            row = by_day.get(day)
            history.append(
                MediaHistoryPoint(
                    date=day,
                    count=row.count if row else 0,
                    bullish=row.bullish if row else 0,
                    neutral=row.neutral if row else 0,
                    bearish=row.bearish if row else 0,
                )
            )
        moments = [r.available_at for r in rows] + [r.available_at for r in raw]
        return StockMedia(
            symbol=symbol,
            as_of=as_of,
            data_through=_utc(max(moments)) if moments else None,
            today=MediaToday(
                count=today_row.count,
                sources=today_row.sources,
                bullish=today_row.bullish,
                neutral=today_row.neutral,
                bearish=today_row.bearish,
                unclassified=today_row.unclassified,
            )
            if today_row
            else MediaToday(),
            window=window,
            attention=base,
            tone=MediaTone(balance=balance, label=label, sample=sample),
            headlines=self._headlines(raw, as_of),
            history=history,
            coverage=coverage,  # type: ignore[arg-type]
            notice=notice,
        )

    @staticmethod
    def _headlines(raw: list[MediaRawRow], as_of: date) -> list[MediaHeadline]:
        """Newest distinct stories of the last week; the same story from two publishers (or
        both paths) is one line, labelled by the first label any copy carries."""
        floor = as_of - timedelta(days=WINDOW_DAYS - 1)
        stories: dict[str, list[MediaRawRow]] = {}
        for row in sorted(raw, key=lambda r: r.published_at, reverse=True):
            if row.published_at.astimezone(TAIPEI).date() >= floor:
                stories.setdefault(row.headline_hash, []).append(row)
        out: list[MediaHeadline] = []
        for digest, copies in stories.items():
            newest = copies[0]
            label = next((c.label for c in copies if c.label is not None), None)
            out.append(
                MediaHeadline(
                    id=digest[:8],
                    title=clean_text(newest.headline, limit=HEADLINE_MAX_CHARS),
                    source=display_source(newest.source),
                    published_at=newest.published_at,
                    label=label,
                    url=newest.url,
                )
            )
        out.sort(key=lambda h: h.published_at, reverse=True)
        return out[:HEADLINE_LIMIT]

    # --- the whole market ----------------------------------------------------------------

    async def market(self, *, as_of: date, limit: int = 10) -> MarketMedia:
        limit = max(1, min(limit, MAX_LIMIT))
        cutoff = taipei_day_end(as_of)
        baseline_days = await self._baseline_days(as_of)
        first = min(
            [baseline_days[0] if baseline_days else as_of, as_of - timedelta(days=WINDOW_DAYS - 1)]
        )
        rows = await self.repository.news_daily_as_of(first, as_of, cutoff)
        collected = set(await self.repository.news_daily_collection_days(first, as_of, cutoff))
        per_symbol: dict[str, dict[date, NewsDaily]] = {}
        for row in rows:
            per_symbol.setdefault(row.symbol, {})[row.day] = row
        window_floor = as_of - timedelta(days=WINDOW_DAYS - 1)
        entries: list[MarketMediaRow] = []
        day_total = 0
        for symbol, by_day in per_symbol.items():
            today_row = by_day.get(as_of)
            window = _window_total([r for d, r in by_day.items() if d >= window_floor], WINDOW_DAYS)
            balance, label, sample = tone(window.bullish, window.bearish, window.neutral)
            count = today_row.count if today_row else 0
            day_total += count
            if not count and sample < 5:
                continue
            base = attention(
                count,
                self._baseline_counts(
                    baseline_days, {d: r.count for d, r in by_day.items()}, collected
                ),
            )
            entries.append(
                MarketMediaRow(
                    symbol=symbol,
                    count=count,
                    sources=today_row.sources if today_row else 0,
                    z=base.z,
                    level=base.level,
                    balance=balance,
                    label=label,
                    sample=sample,
                )
            )
        covered = sorted(
            (e for e in entries if e.count > 0), key=lambda e: (-e.count, -e.sources, e.symbol)
        )[:limit]
        bullish = sorted(
            (e for e in entries if e.balance is not None and e.balance > 0),
            key=lambda e: (-(e.balance or 0), -e.sample, e.symbol),
        )[:limit]
        bearish = sorted(
            (e for e in entries if e.balance is not None and e.balance < 0),
            key=lambda e: ((e.balance or 0), -e.sample, e.symbol),
        )[:limit]
        wanted = {e.symbol for e in (*covered, *bullish, *bearish)}
        if wanted:
            names = await self.repository.news_universe_names()
            for group in (covered, bullish, bearish):
                for entry in group:
                    entry.name = names.get(entry.symbol)
        notice = None
        if not rows:
            notice = NOTICE_MARKET_EMPTY
        elif day_total < THIN_MARKET_DAY:
            notice = NOTICE_THIN_DAY
        return MarketMedia(
            as_of=as_of,
            data_through=_utc(max((r.available_at for r in rows), default=None)),
            most_covered=covered,
            most_bullish=bullish,
            most_bearish=bearish,
            feeds=await self._feeds(cutoff),
            notice=notice,
        )

    async def _feeds(self, cutoff: datetime) -> list[FeedHealth]:
        """Health of each configured publisher: did its latest poll succeed, when, and how many
        distinct matched headlines arrived from it in the 24 hours before ``cutoff``/now."""
        until = min(datetime.now(UTC), cutoff)
        counts = await self.repository.feed_news_counts(until - timedelta(hours=24), until)
        states = {s.url: s for s in await self.repository.feed_states()}
        grouped: dict[str, list] = {}
        for spec in resolve_feeds(self.settings):
            grouped.setdefault(spec.source, []).append(states.get(spec.url))
        health: list[FeedHealth] = []
        for source, source_states in grouped.items():
            known = [s for s in source_states if s is not None]
            fetched = [s.last_ok_at for s in known if s.last_ok_at is not None]
            ok = bool(known) and all(
                s.last_status in ("ok", "not_modified")
                and (s.blocked_until is None or s.blocked_until <= until)
                for s in known
            )
            health.append(
                FeedHealth(
                    source=source,
                    last_fetched_at=_utc(max(fetched)) if fetched else None,
                    items_24h=counts.get(source, 0),
                    ok=ok,
                )
            )
        return health
