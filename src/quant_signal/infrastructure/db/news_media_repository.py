"""Postgres storage for the media layer (whole-feed headlines, daily aggregates, feed state).

Private helpers are prefixed ``_nm_`` so this mixin never collides with the others.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import delete, func, literal, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.news_matching import headline_hash
from quant_signal.domain.media import FeedNewsItem, FeedState, MediaRawRow, NewsDaily
from quant_signal.domain.regulator import STATE_SOURCE_PREFIX
from quant_signal.infrastructure.db.etf_models import EtfDailyRow
from quant_signal.infrastructure.db.models import (
    FetchCoverageRow,
    InstrumentRow,
    MarketStockDayRow,
    NewsItemRow,
)
from quant_signal.infrastructure.db.news_media_models import (
    NewsDailyRow,
    NewsFeedItemRow,
    NewsFeedStateRow,
)

_NM_CHUNK = 500
_NM_NAME_LOOKBACK_DAYS = 10
_NM_FEED_FIELDS = tuple(FeedNewsItem.model_fields)
_NM_DAILY_FIELDS = tuple(NewsDaily.model_fields)
# ``fetch_coverage`` keys of the per-company search slots (``application/news_job.py``).
_NM_SEARCH_SOURCE = "news_sync"
_NM_SEARCH_DATASET = "symbol_news"


def _nm_state(row: NewsFeedStateRow) -> FeedState:
    return FeedState.model_validate({name: getattr(row, name) for name in FeedState.model_fields})


class NewsMediaRepositoryMixin:
    session: AsyncSession

    # --- whole-feed headlines ---------------------------------------------------------

    async def upsert_feed_news(self, items: list[FeedNewsItem]) -> int:
        """Insert headlines; a known ``(symbol, url, source)`` keeps its first-seen
        ``available_at`` and only gains a label it did not have. Returns rows inserted."""
        written = 0
        for offset in range(0, len(items), _NM_CHUNK):
            chunk = items[offset : offset + _NM_CHUNK]
            statement = insert(NewsFeedItemRow).values(
                [item.model_dump(mode="python") for item in chunk]
            )
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                constraint="uq_news_feed_item",
                set_={
                    "sentiment_label": func.coalesce(
                        NewsFeedItemRow.sentiment_label, excluded.sentiment_label
                    ),
                    "sentiment_score": func.coalesce(
                        NewsFeedItemRow.sentiment_score, excluded.sentiment_score
                    ),
                    "classified_at": func.coalesce(
                        NewsFeedItemRow.classified_at, excluded.classified_at
                    ),
                },
            )
            # ``xmax = 0`` is true only for a freshly inserted row (an update sets it).
            result = await self.session.execute(statement.returning(literal_column("(xmax = 0)")))
            written += sum(1 for row in result.all() if row[0])
        await self.session.commit()
        return written

    async def feed_news_by_hash(
        self, hashes: list[str], since: datetime
    ) -> list[tuple[str, str, str, str | None, float | None]]:
        """``(symbol, source, hash, label, score)`` of stored rows with these headline hashes
        first held at or after ``since`` (dedupe window and label reuse)."""
        if not hashes:
            return []
        cls = NewsFeedItemRow
        statement = select(
            cls.symbol, cls.source, cls.headline_hash, cls.sentiment_label, cls.sentiment_score
        ).where(cls.headline_hash.in_(sorted(set(hashes))), cls.available_at >= since)
        return [tuple(row) for row in (await self.session.execute(statement)).all()]  # type: ignore[misc]

    async def feed_news_unclassified(
        self, since: datetime, limit: int, max_failures: int = 3
    ) -> list[FeedNewsItem]:
        """One row per unlabelled headline hash, oldest first, published at or after ``since``,
        skipping headlines given up on (``classify_failures >= max_failures``) in SQL so the
        ``limit`` only ever counts rows that may still be tried."""
        cls = NewsFeedItemRow
        first = (
            select(func.min(cls.id).label("first_id"))
            .where(
                cls.sentiment_label.is_(None),
                cls.published_at >= since,
                cls.classify_failures < max_failures,
            )
            .group_by(cls.headline_hash)
            .subquery()
        )
        statement = (
            select(cls)
            .join(first, cls.id == first.c.first_id)
            .order_by(cls.published_at, cls.id)
            .limit(limit)
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return [
            FeedNewsItem.model_validate({n: getattr(r, n) for n in _NM_FEED_FIELDS}) for r in rows
        ]

    async def note_feed_classify_failures(self, hashes: list[str]) -> None:
        """One more missing/invalid model answer for every unlabelled row of these hashes."""
        if not hashes:
            return
        cls = NewsFeedItemRow
        await self.session.execute(
            update(cls)
            .where(cls.headline_hash.in_(sorted(set(hashes))), cls.sentiment_label.is_(None))
            .values(classify_failures=cls.classify_failures + 1)
        )
        await self.session.commit()

    async def note_news_item_classify_failures(self, keys: list[tuple[str, str, str]]) -> None:
        """The same for search-path rows, keyed ``(symbol, url, source)``."""
        if not keys:
            return
        cls = NewsItemRow
        for symbol, url, source in sorted(set(keys)):
            instrument = select(InstrumentRow.id).where(InstrumentRow.symbol == symbol.upper())
            await self.session.execute(
                update(cls)
                .where(
                    cls.instrument_id.in_(instrument),
                    cls.url == url,
                    cls.source == source,
                    cls.sentiment_label.is_(None),
                )
                .values(classify_failures=cls.classify_failures + 1)
            )
        await self.session.commit()

    async def feed_symbols_for_hashes(self, hashes: list[str]) -> dict[str, list[str]]:
        """Matched symbols per headline hash, in first-seen order (the classifier's subject)."""
        if not hashes:
            return {}
        cls = NewsFeedItemRow
        statement = (
            select(cls.headline_hash, cls.symbol)
            .where(cls.headline_hash.in_(hashes))
            .order_by(cls.id)
        )
        out: dict[str, list[str]] = {}
        for digest, symbol in (await self.session.execute(statement)).all():
            if symbol not in out.setdefault(digest, []):
                out[digest].append(symbol)
        return out

    async def label_feed_news(
        self, labels: dict[str, tuple[str, float]], at: datetime
    ) -> list[tuple[str, datetime]]:
        """Write a label on every still-unlabelled row of each headline hash; returns the
        ``(symbol, published_at)`` of the rows it changed (their daily aggregates move)."""
        changed: list[tuple[str, datetime]] = []
        for digest, (label, score) in labels.items():
            result = await self.session.execute(
                NewsFeedItemRow.__table__.update()
                .where(
                    NewsFeedItemRow.headline_hash == digest,
                    NewsFeedItemRow.sentiment_label.is_(None),
                )
                .values(sentiment_label=label, sentiment_score=score, classified_at=at)
                .returning(NewsFeedItemRow.symbol, NewsFeedItemRow.published_at)
            )
            changed.extend((symbol, published) for symbol, published in result.all())
        await self.session.commit()
        return changed

    async def news_items_unclassified(
        self, since: datetime, limit: int, max_failures: int = 3
    ) -> list:
        """Search-path rows with no label, oldest first, across symbols (classifier backlog);
        rows given up on are skipped in SQL."""
        from quant_signal.domain.models import NewsItem

        statement = (
            select(NewsItemRow, InstrumentRow.symbol)
            .join(InstrumentRow, NewsItemRow.instrument_id == InstrumentRow.id)
            .where(
                NewsItemRow.sentiment_label.is_(None),
                NewsItemRow.published_at >= since,
                NewsItemRow.classify_failures < max_failures,
            )
            .order_by(NewsItemRow.published_at, NewsItemRow.id)
            .limit(limit)
        )
        return [
            NewsItem(
                symbol=symbol,
                headline=row.headline,
                url=row.url,
                source=row.source,
                published_at=row.published_at,
                sentiment_score=row.sentiment_score,
                sentiment_label=row.sentiment_label,
                retrieved_at=row.retrieved_at,
                available_at=row.available_at,
                classified_at=row.classified_at,
                revision=row.revision,
            )
            for row, symbol in (await self.session.execute(statement)).all()
        ]

    async def count_news_classified_since(self, since: datetime) -> int:
        total = 0
        for cls in (NewsFeedItemRow, NewsItemRow):
            statement = select(func.count()).where(cls.classified_at >= since)
            total += (await self.session.execute(statement)).scalar_one()
        return total

    # --- aggregation inputs and outputs -------------------------------------------------

    async def media_raw_rows(
        self,
        *,
        start: datetime,
        end: datetime,
        symbols: list[str] | None = None,
        known_before: datetime | None = None,
    ) -> list[MediaRawRow]:
        """Headlines published in ``[start, end)`` from both tables (feed rows and the
        per-company search rows). With ``known_before`` only rows first held before it, and
        a label written at or after it reads as unclassified."""
        wanted = sorted({s.upper() for s in symbols}) if symbols is not None else None
        out: list[MediaRawRow] = []
        feed = NewsFeedItemRow
        feed_stmt = select(
            feed.symbol,
            feed.headline,
            feed.headline_hash,
            feed.url,
            feed.source,
            feed.published_at,
            feed.available_at,
            feed.sentiment_label,
            feed.classified_at,
        ).where(feed.published_at >= start, feed.published_at < end)
        search = NewsItemRow
        search_stmt = (
            select(
                InstrumentRow.symbol,
                search.headline,
                literal("").label("hash"),
                search.url,
                search.source,
                search.published_at,
                search.available_at,
                search.sentiment_label,
                search.classified_at,
            )
            .join(InstrumentRow, search.instrument_id == InstrumentRow.id)
            .where(search.published_at >= start, search.published_at < end)
        )
        if wanted is not None:
            feed_stmt = feed_stmt.where(feed.symbol.in_(wanted))
            search_stmt = search_stmt.where(InstrumentRow.symbol.in_(wanted))
        if known_before is not None:
            feed_stmt = feed_stmt.where(feed.available_at < known_before)
            search_stmt = search_stmt.where(search.available_at < known_before)
        for statement in (feed_stmt, search_stmt):
            for row in (await self.session.execute(statement)).all():
                symbol, headline, digest, url, source, published, available, label, classified = row
                if (
                    known_before is not None
                    and classified is not None
                    and classified >= known_before
                ):
                    label = None
                out.append(
                    MediaRawRow(
                        symbol=symbol,
                        headline=headline,
                        headline_hash=digest or headline_hash(headline),
                        url=url,
                        source=source,
                        published_at=published,
                        available_at=available,
                        label=label,
                        classified_at=classified,
                    )
                )
        return out

    async def news_daily_latest(
        self, days: list[date], symbols: list[str] | None = None
    ) -> dict[tuple[str, date], NewsDaily]:
        """Newest revision of each ``(symbol, day)`` whatever its availability."""
        if not days:
            return {}
        cls = NewsDailyRow
        statement = (
            select(cls)
            .where(cls.day.in_(sorted(set(days))))
            .distinct(cls.symbol, cls.day)
            .order_by(cls.symbol, cls.day, cls.revision.desc())
        )
        if symbols is not None:
            statement = statement.where(cls.symbol.in_(sorted(set(symbols))))
        rows = (await self.session.execute(statement)).scalars().all()
        return {
            (r.symbol, r.day): NewsDaily.model_validate(
                {n: getattr(r, n) for n in _NM_DAILY_FIELDS}
            )
            for r in rows
        }

    async def append_news_daily(self, rows: list[NewsDaily]) -> int:
        written = 0
        for offset in range(0, len(rows), _NM_CHUNK):
            values = [r.model_dump(mode="python") for r in rows[offset : offset + _NM_CHUNK]]
            statement = insert(NewsDailyRow).values(values).on_conflict_do_nothing()
            written += (await self.session.execute(statement)).rowcount or 0
        await self.session.commit()
        return written

    async def news_daily_as_of(
        self, start: date, end: date, cutoff: datetime, symbols: list[str] | None = None
    ) -> list[NewsDaily]:
        """Per ``(symbol, day)`` in ``[start, end]`` the newest revision known before ``cutoff``.

        Plain column rows and trusted-data model construction: a market-wide read is ~60k rows
        and ORM objects plus validation cost more than the query itself."""
        cls = NewsDailyRow
        statement = (
            select(*(getattr(cls, name) for name in _NM_DAILY_FIELDS))
            .where(cls.day >= start, cls.day <= end, cls.available_at < cutoff)
            .distinct(cls.symbol, cls.day)
            .order_by(cls.symbol, cls.day, cls.revision.desc())
        )
        if symbols is not None:
            statement = statement.where(cls.symbol.in_(sorted(set(symbols))))
        return [
            NewsDaily.model_construct(**dict(zip(_NM_DAILY_FIELDS, row, strict=True)))
            for row in (await self.session.execute(statement)).all()
        ]

    async def news_daily_collection_days(
        self, start: date, end: date, cutoff: datetime
    ) -> list[date]:
        """Days in ``[start, end]`` on which any aggregate was known before ``cutoff``: the days
        this system was collecting, so a quiet stock's zero counts as zero and not as missing."""
        cls = NewsDailyRow
        statement = (
            select(cls.day)
            .where(cls.day >= start, cls.day <= end, cls.available_at < cutoff)
            .group_by(cls.day)
            .order_by(cls.day)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def news_feed_first_ok(self, before: datetime) -> datetime | None:
        """The first successful whole-feed poll known before ``before`` (search state and the
        regulator feeds excluded: their polls say nothing about media coverage)."""
        cls = NewsFeedStateRow
        statement = select(func.min(cls.first_ok_at)).where(
            cls.first_ok_at < before,
            ~cls.url.like("search:%"),
            ~cls.source.like(f"{STATE_SOURCE_PREFIX}%"),
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def news_search_started(
        self, before: datetime, symbols: list[str] | None = None
    ) -> dict[str, datetime]:
        """Per symbol, the first per-company search slot known before ``before``: the earliest
        recorded slot or, for rows older than the slot records, the earliest stored row."""
        wanted = sorted({s.upper() for s in symbols}) if symbols is not None else None
        slots = (
            select(FetchCoverageRow.symbol, func.min(FetchCoverageRow.fetched_at))
            .where(
                FetchCoverageRow.source == _NM_SEARCH_SOURCE,
                FetchCoverageRow.dataset == _NM_SEARCH_DATASET,
                FetchCoverageRow.fetched_at < before,
            )
            .group_by(FetchCoverageRow.symbol)
        )
        rows = (
            select(InstrumentRow.symbol, func.min(NewsItemRow.available_at))
            .join(InstrumentRow, NewsItemRow.instrument_id == InstrumentRow.id)
            .where(NewsItemRow.available_at < before)
            .group_by(InstrumentRow.symbol)
        )
        if wanted is not None:
            slots = slots.where(FetchCoverageRow.symbol.in_(wanted))
            rows = rows.where(InstrumentRow.symbol.in_(wanted))
        out: dict[str, datetime] = {}
        for statement in (slots, rows):
            for symbol, moment in (await self.session.execute(statement)).all():
                if moment is not None and (symbol not in out or moment < out[symbol]):
                    out[symbol] = moment
        return out

    # --- feed state, universe names, retention ------------------------------------------

    async def feed_states(self) -> list[FeedState]:
        rows = (await self.session.execute(select(NewsFeedStateRow))).scalars().all()
        return [_nm_state(r) for r in rows]

    async def save_feed_state(self, state: FeedState) -> None:
        values = state.model_dump(mode="python")
        statement = insert(NewsFeedStateRow).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=["url"],
            set_={k: v for k, v in values.items() if k != "url"},
        )
        await self.session.execute(statement)
        await self.session.commit()

    async def feed_news_counts(self, since: datetime, until: datetime) -> dict[str, int]:
        """Distinct headlines per source first held in ``[since, until)``."""
        cls = NewsFeedItemRow
        statement = (
            select(cls.source, func.count(func.distinct(cls.headline_hash)))
            .where(cls.available_at >= since, cls.available_at < until)
            .group_by(cls.source)
        )
        return {source: count for source, count in (await self.session.execute(statement)).all()}

    async def news_universe_names(self) -> dict[str, str]:
        """``{symbol: name}`` of every listed stock (``market_stock_daily``) and ETF
        (``etf_daily``) seen in the last days, newest name wins."""
        names: dict[str, str] = {}
        for cls in (MarketStockDayRow, EtfDailyRow):
            newest = select(func.max(cls.trading_date)).scalar_subquery()
            statement = (
                select(cls.symbol, cls.name)
                .where(cls.trading_date >= newest - _NM_NAME_LOOKBACK_DAYS)
                .distinct(cls.symbol)
                .order_by(cls.symbol, cls.trading_date.desc())
            )
            for symbol, name in (await self.session.execute(statement)).all():
                if name and symbol not in names:
                    names[symbol] = name
        return names

    async def purge_news_before(self, before: datetime) -> dict[str, int]:
        """Delete whole-feed headlines published before ``before`` (daily aggregates stay).

        The pre-existing per-company ``news_items`` table is left alone: news history and
        backtests read it, and it never had a retention."""
        feed = await self.session.execute(
            delete(NewsFeedItemRow).where(NewsFeedItemRow.published_at < before)
        )
        await self.session.commit()
        return {"news_feed_items": feed.rowcount or 0}
