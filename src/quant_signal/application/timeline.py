"""Read side of the announcement-and-coverage timeline (公告與報導時間軸).

One stock: its 重大訊息 and the media reports about it on one time line, the reports about the
same thing grouped under the announcement (``timeline_linking``), the lead or lag between them,
and the price around each group (``timeline_price``). Market-wide: the recent announcements the
media reported more than a day earlier.

Timestamps, and which one is used:

- official: ``announced_at``, the exchange's own announcement time (to the second). The
  ex-rights schedule rows carry no announcement time (the first fetch stands in), so they are
  shown but never linked or counted.
- media: the publisher's ``published_at`` when it is believable; when it lies after the moment
  this system first held the row the first-seen time is used instead (``time_basis``).

Point-in-time: official rows are read as of the end of ``as_of`` by the moment this system held
them (``available_at``), media rows likewise, prices by their own availability. For a recent
announcement the "after" part of the price context is simply not there yet.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.news_feeds import display_source
from quant_signal.application.news_matching import clean_text
from quant_signal.application.official_queries import as_of_cutoff, classify_event
from quant_signal.application.ports import QuantRepository
from quant_signal.application.result_cache import ResultCache
from quant_signal.application.stocks import normalize_listed_symbol
from quant_signal.application.timeline_linking import (
    LINK_AFTER,
    LINK_BEFORE,
    MediaItem,
    OfficialItem,
    Reported,
    company_names,
    effective_at,
    group_lead,
    is_early,
    link_media,
    media_moment,
    median_lead,
    session_of,
)
from quant_signal.application.timeline_price import group_price, pre_move, stock_returns
from quant_signal.domain.media import MediaRawRow
from quant_signal.domain.models import MarketEvent
from quant_signal.domain.timeline import (
    LABEL_TEXT,
    CrowdDay,
    GroupPrice,
    MediaFirstList,
    MediaFirstRow,
    StockTimeline,
    TimelineEntry,
    TimelineGroup,
    TimelinePrices,
    TimelineSummary,
)

DEFAULT_DAYS = 60
MAX_DAYS = 90
# The market-wide list links every company that has an announcement: a shorter window.
MAX_MARKET_DAYS = 30
DEFAULT_LIMIT = 40
MAX_LIMIT = 200
MIN_LEAD_HOURS = 24.0
# Prices are read this far before the earliest group so its 3 "before" sessions exist
# (a long holiday can swallow more than a week of calendar days).
PRICE_LOOKBACK_DAYS = 25
# Prices are read from one fixed date per (as_of, days), so the all-market average series is
# shared by every stock and every page (a group can start ``LINK_BEFORE`` before the window).
PRICE_START_PAD = PRICE_LOOKBACK_DAYS + LINK_BEFORE.days + 2

# Results shared between requests, keyed on the market-data version like the sector views.
_market_list_cache = ResultCache(max_entries=8)
_market_mean_cache = ResultCache(max_entries=8)

NOTES = [
    "公告時間取自交易所重大訊息的發言時間；報導時間取自媒體自己標示的發佈時間，"
    "標示時間晚於本系統首次收錄時改用首次收錄時間。",
    "報導與公告的配對是用同一家公司、公告前 3 天到後 5 天內、且標題談到同一件事的規則判斷；"
    "報導早於公告時，標題還必須與公告有共同的關鍵詞。只是參考，可能漏掉或誤配。",
    "報導只涵蓋本系統收錄的新聞來源，且收錄起點晚於部分公告；沒有看到報導不代表沒有報導。",
    "月營收、法說會這類預定要公布的事項，常在公告前就有預告報導；澄清公告本來就是回應媒體報導。"
    "報導早於公告是這些情況的正常現象，標題比對也看不出誰先知道什麼。",
    "只有日期沒有時間的報導：與公告同一天者無法判斷先後（標「同日」）；其他日子以該日結束算起，"
    "結果僅供參考，不列入中位數與先見報清單。",
    "盤後（13:30 以後）或休市日的項目算入下一個交易日；後 5 日報酬在資料還沒出現前不顯示。",
]


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC)


def official_entry(event: MarketEvent) -> TimelineEntry:
    classified = classify_event(event)
    return TimelineEntry(
        key=f"official:{event.kind}:{event.external_key}",
        kind="official",
        at=_utc(event.announced_at),
        time_basis="announced" if event.kind == "material" else "first_seen",
        first_seen_at=_utc(event.available_at),
        session=session_of(event.announced_at),
        title=event.title,
        source="重大訊息" if event.kind == "material" else "除權息預告",
        event_kind=event.kind,
        category=classified.category,
        polarity=classified.polarity,
    )


def media_entry(row: MediaRawRow) -> TimelineEntry:
    at, basis, date_only = media_moment(row.published_at, row.available_at)
    early = basis == "published" and is_early(row.published_at, row.available_at)
    return TimelineEntry(
        key=f"media:{row.headline_hash}",
        kind="media",
        at=_utc(at),
        time_basis=basis,  # type: ignore[arg-type]
        first_seen_at=_utc(row.available_at),
        session=session_of(at),
        title=clean_text(row.headline, limit=200),
        source=display_source(row.source),
        url=row.url,
        date_only=date_only,
        approximate=date_only or early,
    )


def first_report(reports: list[TimelineEntry]) -> TimelineEntry:
    """The earliest report, a date-only one counted from the end of its date."""
    return min(reports, key=lambda m: (effective_at(m.at, m.date_only), m.key))


def dedupe_media(rows: list[MediaRawRow]) -> list[TimelineEntry]:
    """One entry per story (headline hash), the earliest copy; oldest first."""
    best: dict[str, TimelineEntry] = {}
    for row in rows:
        entry = media_entry(row)
        known = best.get(entry.key)
        if known is None or entry.at < known.at:
            best[entry.key] = entry
    return sorted(best.values(), key=lambda e: (e.at, e.key))


def build_groups(
    symbol: str,
    name: str | None,
    events: list[MarketEvent],
    media: list[TimelineEntry],
    window_start: datetime,
) -> list[TimelineGroup]:
    """Link ``media`` to ``events`` and return every group, newest first, without prices."""
    officials = {e.key: e for e in (official_entry(ev) for ev in events)}
    by_key = {e.key: e for e in media}
    items = [
        OfficialItem(
            key=entry.key,
            at=entry.at,
            title=entry.title,
            category=entry.category,
            linkable=entry.event_kind == "material",
        )
        for entry in officials.values()
    ]
    links, unlinked = link_media(
        items,
        [MediaItem(m.key, m.at, m.title) for m in media],
        company_names(symbol, name),
    )
    groups: list[TimelineGroup] = []
    for link in links:
        official = officials[link.official_key]
        reports = [by_key[k] for k in link.media_keys]
        if not reports:
            groups.append(
                TimelineGroup(
                    id=official.key,
                    kind="official_only",
                    official=official,
                    first_at=official.at,
                    session=official.session,
                )
            )
            continue
        label, lead, approximate = group_lead(
            official.at, [Reported(m.at, m.date_only, m.approximate) for m in reports]
        )
        if official.category == "clarification":
            label = "clarification"  # answers a press report: media first by definition
        first_at = first_report(reports).at
        earliest = official.at if label == "same_day" else min(official.at, first_at)
        groups.append(
            TimelineGroup(
                id=official.key,
                kind="linked",
                official=official,
                media=reports,
                first_at=earliest,
                session=official.session if label == "same_day" else session_of(earliest),
                label=label,  # type: ignore[arg-type]
                label_text=LABEL_TEXT[label],
                lead_hours=round(lead, 1) if lead is not None else None,
                approximate=approximate,
            )
        )
    # an ex-rights schedule row is never linked: it is its own group
    linked_keys = {g.official.key for g in groups if g.official}
    for key, official in officials.items():
        if key not in linked_keys:
            groups.append(
                TimelineGroup(
                    id=key,
                    kind="official_only",
                    official=official,
                    first_at=official.at,
                    session=official.session,
                )
            )
    for key in unlinked:
        report = by_key[key]
        if report.at >= window_start:
            groups.append(
                TimelineGroup(
                    id=key,
                    kind="media_only",
                    media=[report],
                    first_at=report.at,
                    session=report.session,
                )
            )
    # announcements loaded only so a nearby report is not given to the wrong one: not shown
    start = window_start
    groups = [g for g in groups if g.official is None or g.official.at >= start]
    groups.sort(key=lambda g: (g.first_at, g.id), reverse=True)
    return groups


def is_measured(group: TimelineGroup) -> bool:
    """A lead worth aggregating: a real lag, neither a reply to a press report, nor a same-day
    report of unknown order, nor built on an unreliable time."""
    return (
        group.kind == "linked"
        and group.lead_hours is not None
        and group.label in ("media_first", "official_first", "simultaneous")
        and not group.approximate
    )


def summarize(groups: list[TimelineGroup]) -> TimelineSummary:
    material = [g for g in groups if g.official and g.official.event_kind == "material"]
    linked = [g for g in material if g.kind == "linked"]
    counts = defaultdict(int)
    for group in linked:
        counts[group.label or "simultaneous"] += 1
    return TimelineSummary(
        official_events=len(material),
        with_media=len(linked),
        media_first=counts["media_first"],
        official_first=counts["official_first"],
        simultaneous=counts["simultaneous"],
        clarification=counts["clarification"],
        same_day=counts["same_day"],
        approximate=sum(1 for g in linked if g.approximate),
        median_lead_hours=median_lead([g.lead_hours for g in linked if is_measured(g)]),  # type: ignore[misc]
        media_items=sum(len(g.media) for g in groups),
        unlinked_media=sum(1 for g in groups if g.kind == "media_only"),
    )


def link_everything(
    own: dict[str, list[MarketEvent]],
    media: dict[str, list[MediaRawRow]],
    names: dict[str, str],
    window_start: datetime,
    min_hours: float,
) -> list[tuple[str, TimelineGroup]]:
    """The market list's candidates: linked groups with a measured lead above ``min_hours``.

    CPU work (regex linking of every company): the service runs it off the event loop.
    """
    found: list[tuple[str, TimelineGroup]] = []
    for symbol, events in own.items():
        reports = dedupe_media(media.get(symbol, []))
        if not reports:
            continue
        for group in build_groups(symbol, names.get(symbol), events, reports, window_start):
            if (
                is_measured(group)
                and group.label == "media_first"
                and group.lead_hours is not None
                and group.lead_hours > min_hours
            ):
                found.append((symbol, group))
    found.sort(key=lambda item: (item[1].official.at, item[0]), reverse=True)  # type: ignore[union-attr]
    return found


class TimelineService:
    def __init__(self, repository: QuantRepository) -> None:
        self.repository = repository

    async def _media(
        self, symbols: list[str], link_start: datetime, cutoff: datetime
    ) -> dict[str, list[MediaRawRow]]:
        # Reports from ``LINK_BEFORE`` before the earliest announcement read. ``end`` runs a
        # day past the cutoff so a row dated in the future (and then dated by its first-seen
        # time) is not lost; ``known_before`` keeps the read point-in-time. Bounded by
        # ``published_at`` (``ix_news_feed_items_symbol_published``,
        # ``ix_news_item_instrument_published``).
        rows = await self.repository.media_raw_rows(
            start=link_start - LINK_BEFORE,
            end=cutoff + timedelta(days=1),
            symbols=symbols,
            known_before=cutoff,
        )
        by_symbol: dict[str, list[MediaRawRow]] = defaultdict(list)
        for row in rows:
            by_symbol[row.symbol].append(row)
        return by_symbol

    async def _market_mean(self, start: date, as_of: date) -> dict[date, float]:
        """The all-market average return series, shared by every stock and every page."""
        version = await self.repository.market_data_version()
        released = (
            version.newest_available_at is None
            or version.newest_available_at <= datetime.now(UTC)
        )
        key = (self.repository.cache_namespace, version.fingerprint, released, start, as_of)
        return await _market_mean_cache.get_or_compute(
            key, lambda: self.repository.timeline_market_mean(start, as_of)
        )

    async def _prices(self, symbols: list[str], start: date, as_of: date) -> TimelinePrices:
        stock = await self.repository.timeline_stock_prices(symbols, start, as_of)
        return TimelinePrices(stock=stock, market=await self._market_mean(start, as_of))

    async def stock(
        self,
        raw_symbol: str,
        *,
        as_of: date,
        days: int = DEFAULT_DAYS,
        limit: int = DEFAULT_LIMIT,
        scope: str = "all",
    ) -> StockTimeline:
        symbol = await normalize_listed_symbol(self.repository, raw_symbol)
        days = max(1, min(days, MAX_DAYS))
        cutoff = as_of_cutoff(as_of)
        start_day = as_of - timedelta(days=days)
        window_start = datetime.combine(start_day, time.min, TAIPEI)
        # Announcements are read from ``LINK_AFTER`` before the window so a report about one
        # of them is not linked to a later, wrong announcement; those groups are dropped
        # again after linking. Bounded by ``announced_at`` (``ix_market_events_symbol_announced``).
        link_start = window_start - LINK_AFTER
        events = await self.repository.timeline_events([symbol], link_start, cutoff)
        name = (await self.repository.timeline_names([symbol], as_of)).get(symbol)
        rows = (await self._media([symbol], link_start, cutoff)).get(symbol, [])
        media = dedupe_media(rows)
        prices = await self._prices(
            [symbol], start_day - timedelta(days=PRICE_START_PAD), as_of
        )
        groups = await asyncio.to_thread(
            build_groups, symbol, name, events, media, _utc(window_start)
        )
        returns = stock_returns(prices.stock.get(symbol, []))
        for group in groups:
            group.price = group_price(group.session, returns, prices.market)
        summary = summarize(groups)
        if scope == "official":
            groups = [g for g in groups if g.official is not None]

        views = await self.repository.social_post_views(start_day, as_of, cutoff, symbol)
        posts: dict[date, int] = defaultdict(int)
        for view in views:
            if not view.is_reply:
                posts[view.post_date] += 1
        moments = [g.official.first_seen_at for g in groups if g.official] + [
            m.first_seen_at for g in groups for m in g.media
        ]
        return StockTimeline(
            symbol=symbol,
            name=name,
            as_of=as_of,
            days=days,
            window_start=start_day,
            data_through=max(moments) if moments else None,
            summary=summary,
            scope="official" if scope == "official" else "all",
            total_groups=len(groups),
            groups=groups[: max(1, min(limit, MAX_LIMIT))],
            crowd=[CrowdDay(date=d, posts=n) for d, n in sorted(posts.items())],
            notes=list(NOTES),
        )

    async def _market_candidates(
        self, as_of: date, days: int, min_hours: float
    ) -> tuple[dict[str, str], list[tuple[str, TimelineGroup]]]:
        cutoff = as_of_cutoff(as_of)
        window_start = datetime.combine(as_of - timedelta(days=days), time.min, TAIPEI)
        link_start = window_start - LINK_AFTER
        # Bounded by ``announced_at`` (``ix_market_events_announced``): only the window is ranked.
        events = await self.repository.timeline_events(
            None, link_start, cutoff, material_only=True
        )
        symbols = sorted({e.symbol for e in events})
        if not symbols:
            return {}, []
        names = await self.repository.timeline_names(symbols, as_of)
        media = await self._media(symbols, link_start, cutoff)
        own: dict[str, list[MarketEvent]] = defaultdict(list)
        for event in events:
            if media.get(event.symbol):
                own[event.symbol].append(event)
        found = await asyncio.to_thread(
            link_everything, own, media, names, _utc(window_start), min_hours
        )
        return {s: names[s] for s in {s for s, _ in found} if s in names}, found

    async def media_first(
        self,
        *,
        as_of: date,
        days: int = 30,
        min_hours: float = MIN_LEAD_HOURS,
        limit: int = 20,
        offset: int = 0,
    ) -> MediaFirstList:
        """Recent announcements a linked media report preceded by more than ``min_hours``.

        Only groups with a measured lead: replies to press reports (clarifications), reports
        with only a date and approximate times are not listed. The linking runs once per
        (as_of, days, min_hours) and data version; pages read the cached candidates.
        """
        days = max(1, min(days, MAX_MARKET_DAYS))
        version = await self.repository.market_data_version()
        released = (
            version.newest_available_at is None
            or version.newest_available_at <= datetime.now(UTC)
        )
        key = (
            self.repository.cache_namespace,
            version.fingerprint,
            released,
            as_of,
            days,
            min_hours,
        )
        names, found = await _market_list_cache.get_or_compute(
            key, lambda: self._market_candidates(as_of, days, min_hours)
        )
        total = len(found)
        page = found[offset : offset + limit]

        rows: list[MediaFirstRow] = []
        if page:
            wanted = sorted({symbol for symbol, _ in page})
            start = as_of - timedelta(days=days) - timedelta(days=PRICE_START_PAD)
            prices = await self._prices(wanted, start, as_of)
            returns = {s: stock_returns(prices.stock.get(s, [])) for s in wanted}
            for symbol, group in page:
                official = group.official
                first = first_report(group.media)
                rows.append(
                    MediaFirstRow(
                        symbol=symbol,
                        name=names.get(symbol),
                        official=official,  # type: ignore[arg-type]
                        first_media=first,
                        media_count=len(group.media),
                        lead_hours=group.lead_hours or 0.0,
                        pre_move=pre_move(
                            session_of(first.at),
                            official.session,  # type: ignore[union-attr]
                            returns[symbol],
                            prices.market,
                        ),
                    )
                )
        return MediaFirstList(
            as_of=as_of,
            days=days,
            min_lead_hours=min_hours,
            total=total,
            offset=offset,
            limit=limit,
            rows=rows,
            notes=list(NOTES),
        )


__all__ = ["GroupPrice", "TimelinePrices", "TimelineService"]
