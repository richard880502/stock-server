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

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.news_feeds import display_source
from quant_signal.application.news_matching import clean_text
from quant_signal.application.official_queries import as_of_cutoff, classify_event
from quant_signal.application.ports import QuantRepository
from quant_signal.application.stocks import normalize_listed_symbol
from quant_signal.application.timeline_linking import (
    LINK_BEFORE,
    MediaItem,
    OfficialItem,
    company_names,
    lead_hours,
    lead_label,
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
DEFAULT_LIMIT = 40
MAX_LIMIT = 200
MIN_LEAD_HOURS = 24.0
# Prices are read this far before the earliest group so its 3 "before" sessions exist
# (a long holiday can swallow more than a week of calendar days).
PRICE_LOOKBACK_DAYS = 25

NOTES = [
    "公告時間取自交易所重大訊息的發言時間；報導時間取自媒體自己標示的發佈時間，"
    "標示時間晚於本系統首次收錄時改用首次收錄時間。",
    "報導與公告的配對是用同一家公司、公告前 3 天到後 5 天內、且標題談到同一件事的規則判斷，"
    "只是參考，可能漏掉或誤配。",
    "報導只涵蓋本系統收錄的新聞來源，且收錄起點晚於部分公告；沒有看到報導不代表沒有報導。",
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
    )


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
        first = min(reports, key=lambda m: m.at)
        lead = lead_hours(official.at, first.at)
        label = lead_label(lead)
        earliest = min(official.at, first.at)
        groups.append(
            TimelineGroup(
                id=official.key,
                kind="linked",
                official=official,
                media=reports,
                first_at=earliest,
                session=session_of(earliest),
                label=label,  # type: ignore[arg-type]
                label_text=LABEL_TEXT[label],
                lead_hours=round(lead, 1),
                approximate=first.date_only,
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
    groups.sort(key=lambda g: (g.first_at, g.id), reverse=True)
    return groups


def summarize(groups: list[TimelineGroup]) -> TimelineSummary:
    material = [g for g in groups if g.official and g.official.event_kind == "material"]
    linked = [g for g in material if g.kind == "linked"]
    counts = {"media_first": 0, "official_first": 0, "simultaneous": 0}
    for group in linked:
        counts[group.label or "simultaneous"] += 1
    return TimelineSummary(
        official_events=len(material),
        with_media=len(linked),
        media_first=counts["media_first"],
        official_first=counts["official_first"],
        simultaneous=counts["simultaneous"],
        median_lead_hours=median_lead([g.lead_hours for g in linked if g.lead_hours is not None]),
        media_items=sum(len(g.media) for g in groups),
        unlinked_media=sum(1 for g in groups if g.kind == "media_only"),
    )


class TimelineService:
    def __init__(self, repository: QuantRepository) -> None:
        self.repository = repository

    async def _media(
        self, symbols: list[str], start: datetime, cutoff: datetime
    ) -> dict[str, list[MediaRawRow]]:
        # ``end`` runs a day past the cutoff so a row dated in the future (and then dated by
        # its first-seen time) is not lost; ``known_before`` is what keeps the read point-in-time.
        rows = await self.repository.media_raw_rows(
            start=start - LINK_BEFORE,
            end=cutoff + timedelta(days=1),
            symbols=symbols,
            known_before=cutoff,
        )
        by_symbol: dict[str, list[MediaRawRow]] = defaultdict(list)
        for row in rows:
            by_symbol[row.symbol].append(row)
        return by_symbol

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
        events = await self.repository.list_market_events([symbol], window_start, cutoff)
        # an ex-rights row stays listed until its date passes: keep the ones first seen in range
        events = [e for e in events if e.announced_at >= window_start]
        name = (await self.repository.timeline_names([symbol], as_of)).get(symbol)
        rows = (await self._media([symbol], window_start, cutoff)).get(symbol, [])
        media = dedupe_media(rows)

        start_session = min(
            [start_day, *(e.session for e in media if e.at >= _utc(window_start))]
        )
        prices = await self.repository.timeline_prices(
            [symbol], start_session - timedelta(days=PRICE_LOOKBACK_DAYS), as_of
        )
        groups = build_groups(symbol, name, events, media, _utc(window_start))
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

    async def media_first(
        self,
        *,
        as_of: date,
        days: int = 30,
        min_hours: float = MIN_LEAD_HOURS,
        limit: int = 20,
        offset: int = 0,
    ) -> MediaFirstList:
        """Recent announcements a linked media report preceded by more than ``min_hours``."""
        days = max(1, min(days, MAX_DAYS))
        cutoff = as_of_cutoff(as_of)
        start_day = as_of - timedelta(days=days)
        window_start = datetime.combine(start_day, time.min, TAIPEI)
        events = [
            e
            for e in await self.repository.list_market_events(None, window_start, cutoff)
            if e.kind == "material" and e.announced_at >= window_start
        ]
        symbols = sorted({e.symbol for e in events})
        names = await self.repository.timeline_names(symbols, as_of) if symbols else {}
        media_rows = await self._media(symbols, window_start, cutoff) if symbols else {}
        by_symbol_events: dict[str, list[MarketEvent]] = defaultdict(list)
        for event in events:
            by_symbol_events[event.symbol].append(event)

        found: list[tuple[str, TimelineGroup]] = []
        for symbol, own in by_symbol_events.items():
            media = dedupe_media(media_rows.get(symbol, []))
            if not media:
                continue
            for group in build_groups(symbol, names.get(symbol), own, media, _utc(window_start)):
                if (
                    group.kind == "linked"
                    and group.lead_hours is not None
                    and group.lead_hours > min_hours
                ):
                    found.append((symbol, group))
        found.sort(key=lambda item: (item[1].official.at, item[0]), reverse=True)  # type: ignore[union-attr]
        total = len(found)
        page = found[offset : offset + limit]

        rows: list[MediaFirstRow] = []
        if page:
            wanted = sorted({symbol for symbol, _ in page})
            earliest = min(g.session for _, g in page)
            prices = await self.repository.timeline_prices(
                wanted, earliest - timedelta(days=PRICE_LOOKBACK_DAYS), as_of
            )
            returns = {s: stock_returns(prices.stock.get(s, [])) for s in wanted}
            for symbol, group in page:
                official = group.official
                first = min(group.media, key=lambda m: m.at)
                rows.append(
                    MediaFirstRow(
                        symbol=symbol,
                        name=names.get(symbol),
                        official=official,  # type: ignore[arg-type]
                        first_media=first,
                        media_count=len(group.media),
                        lead_hours=group.lead_hours or 0.0,
                        pre_move=pre_move(
                            first.session, official.session, returns[symbol], prices.market  # type: ignore[union-attr]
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
