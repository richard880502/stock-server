"""In-memory twin of ``db/news_media_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from datetime import date, datetime

from quant_signal.application.news_matching import headline_hash
from quant_signal.domain.media import FeedNewsItem, FeedState, MediaRawRow, NewsDaily
from quant_signal.domain.models import NewsItem
from quant_signal.domain.regulator import STATE_SOURCE_PREFIX
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.news_media_models import (
    NewsDailyRow,
    NewsFeedItemRow,
    NewsFeedStateRow,
)

_NM_NAME_LOOKBACK_DAYS = 10


class MemoryNewsMediaMixin:
    def _nm_feed(self) -> dict[tuple[str, str, str], FeedNewsItem]:
        return self.__dict__.setdefault("_nm_feed_items", {})

    def _nm_daily(self) -> dict[tuple[str, date, int], NewsDaily]:
        return self.__dict__.setdefault("_nm_daily_rows", {})

    def _nm_states(self) -> dict[str, FeedState]:
        return self.__dict__.setdefault("_nm_feed_states", {})

    def _nm_search_failures(self) -> dict[tuple[str, str, str], int]:
        return self.__dict__.setdefault("_nm_search_failure_counts", {})

    async def upsert_feed_news(self, items: list[FeedNewsItem]) -> int:
        store, written = self._nm_feed(), 0
        for item in items:
            enforce_column_limits(NewsFeedItemRow, item.model_dump())
            key = (item.symbol, item.url, item.source)
            previous = store.get(key)
            if previous is None:
                store[key] = item
                written += 1
            elif previous.sentiment_label is None and item.sentiment_label is not None:
                store[key] = previous.model_copy(
                    update={
                        "sentiment_label": item.sentiment_label,
                        "sentiment_score": item.sentiment_score,
                        "classified_at": item.classified_at,
                    }
                )
        return written

    async def feed_news_by_hash(
        self, hashes: list[str], since: datetime
    ) -> list[tuple[str, str, str, str | None, float | None]]:
        wanted = set(hashes)
        return [
            (i.symbol, i.source, i.headline_hash, i.sentiment_label, i.sentiment_score)
            for i in self._nm_feed().values()
            if i.headline_hash in wanted and i.available_at >= since
        ]

    async def feed_news_unclassified(
        self, since: datetime, limit: int, max_failures: int = 3
    ) -> list[FeedNewsItem]:
        seen: set[str] = set()
        rows = sorted(
            (
                i
                for i in self._nm_feed().values()
                if i.sentiment_label is None
                and i.published_at >= since
                and i.classify_failures < max_failures
            ),
            key=lambda i: i.published_at,
        )
        out: list[FeedNewsItem] = []
        for item in rows:
            if item.headline_hash not in seen:
                seen.add(item.headline_hash)
                out.append(item)
        return out[:limit]

    async def note_feed_classify_failures(self, hashes: list[str]) -> None:
        wanted, store = set(hashes), self._nm_feed()
        for key, item in list(store.items()):
            if item.headline_hash in wanted and item.sentiment_label is None:
                store[key] = item.model_copy(
                    update={"classify_failures": item.classify_failures + 1}
                )

    async def note_news_item_classify_failures(self, keys: list[tuple[str, str, str]]) -> None:
        failures = self._nm_search_failures()
        for symbol, url, source in set(keys):
            key = (symbol.upper(), url, source)
            failures[key] = failures.get(key, 0) + 1

    async def feed_symbols_for_hashes(self, hashes: list[str]) -> dict[str, list[str]]:
        wanted = set(hashes)
        out: dict[str, list[str]] = {}
        for item in self._nm_feed().values():
            if item.headline_hash in wanted and item.symbol not in out.setdefault(
                item.headline_hash, []
            ):
                out[item.headline_hash].append(item.symbol)
        return out

    async def label_feed_news(
        self, labels: dict[str, tuple[str, float]], at: datetime
    ) -> list[tuple[str, datetime]]:
        store, changed = self._nm_feed(), []
        for key, item in list(store.items()):
            verdict = labels.get(item.headline_hash)
            if verdict is not None and item.sentiment_label is None:
                store[key] = item.model_copy(
                    update={
                        "sentiment_label": verdict[0],
                        "sentiment_score": verdict[1],
                        "classified_at": at,
                    }
                )
                changed.append((item.symbol, item.published_at))
        return changed

    async def news_items_unclassified(
        self, since: datetime, limit: int, max_failures: int = 3
    ) -> list[NewsItem]:
        failures = self._nm_search_failures()
        rows = [
            item
            for items in self.news_items.values()  # type: ignore[attr-defined]
            for item in items
            if item.sentiment_label is None
            and item.published_at >= since
            and failures.get((item.symbol.upper(), item.url, item.source), 0) < max_failures
        ]
        return sorted(rows, key=lambda item: item.published_at)[:limit]

    async def count_news_classified_since(self, since: datetime) -> int:
        feed = sum(
            1 for i in self._nm_feed().values() if i.classified_at and i.classified_at >= since
        )
        search = sum(
            1
            for items in self.news_items.values()  # type: ignore[attr-defined]
            for i in items
            if i.classified_at and i.classified_at >= since
        )
        return feed + search

    async def media_raw_rows(
        self,
        *,
        start: datetime,
        end: datetime,
        symbols: list[str] | None = None,
        known_before: datetime | None = None,
    ) -> list[MediaRawRow]:
        wanted = {s.upper() for s in symbols} if symbols is not None else None
        rows = [
            MediaRawRow(
                symbol=i.symbol,
                headline=i.headline,
                headline_hash=i.headline_hash,
                url=i.url,
                source=i.source,
                published_at=i.published_at,
                available_at=i.available_at,
                label=i.sentiment_label,
                classified_at=i.classified_at,
            )
            for i in self._nm_feed().values()
        ]
        for items in self.news_items.values():  # type: ignore[attr-defined]
            rows.extend(
                MediaRawRow(
                    symbol=n.symbol.upper(),
                    headline=n.headline,
                    headline_hash=headline_hash(n.headline),
                    url=n.url,
                    source=n.source,
                    published_at=n.published_at,
                    available_at=n.available_at or n.retrieved_at,
                    label=n.sentiment_label,
                    classified_at=n.classified_at,
                )
                for n in items
            )
        out: list[MediaRawRow] = []
        for row in rows:
            if not (start <= row.published_at < end):
                continue
            if wanted is not None and row.symbol not in wanted:
                continue
            if known_before is not None:
                if row.available_at >= known_before:
                    continue
                if row.classified_at is not None and row.classified_at >= known_before:
                    row = row.model_copy(update={"label": None})
            out.append(row)
        return out

    async def news_daily_latest(
        self, days: list[date], symbols: list[str] | None = None
    ) -> dict[tuple[str, date], NewsDaily]:
        wanted_days = set(days)
        wanted = set(symbols) if symbols is not None else None
        out: dict[tuple[str, date], NewsDaily] = {}
        for row in self._nm_daily().values():
            if row.day not in wanted_days or (wanted is not None and row.symbol not in wanted):
                continue
            key = (row.symbol, row.day)
            if key not in out or row.revision > out[key].revision:
                out[key] = row
        return out

    async def append_news_daily(self, rows: list[NewsDaily]) -> int:
        store, written = self._nm_daily(), 0
        for row in rows:
            enforce_column_limits(NewsDailyRow, row.model_dump())
            key = (row.symbol, row.day, row.revision)
            if key not in store:
                store[key] = row
                written += 1
        return written

    async def news_daily_as_of(
        self, start: date, end: date, cutoff: datetime, symbols: list[str] | None = None
    ) -> list[NewsDaily]:
        wanted = set(symbols) if symbols is not None else None
        best: dict[tuple[str, date], NewsDaily] = {}
        for row in self._nm_daily().values():
            if not (start <= row.day <= end) or row.available_at >= cutoff:
                continue
            if wanted is not None and row.symbol not in wanted:
                continue
            key = (row.symbol, row.day)
            if key not in best or row.revision > best[key].revision:
                best[key] = row
        return sorted(best.values(), key=lambda r: (r.symbol, r.day))

    async def news_daily_collection_days(
        self, start: date, end: date, cutoff: datetime
    ) -> list[date]:
        return sorted(
            {
                r.day
                for r in self._nm_daily().values()
                if start <= r.day <= end and r.available_at < cutoff
            }
        )

    async def news_feed_first_ok(self, before: datetime) -> datetime | None:
        moments = [
            s.first_ok_at
            for s in self._nm_states().values()
            if s.first_ok_at is not None
            and s.first_ok_at < before
            and not s.url.startswith("search:")
            and not s.source.startswith(STATE_SOURCE_PREFIX)
        ]
        return min(moments, default=None)

    async def news_search_started(
        self, before: datetime, symbols: list[str] | None = None
    ) -> dict[str, datetime]:
        wanted = {s.upper() for s in symbols} if symbols is not None else None
        out: dict[str, datetime] = {}

        def note(symbol: str, moment: datetime | None) -> None:
            symbol = symbol.upper()
            if moment is None or moment >= before or (wanted is not None and symbol not in wanted):
                return
            if symbol not in out or moment < out[symbol]:
                out[symbol] = moment

        for (source, dataset, symbol, _), entry in self.fetch_coverage.items():  # type: ignore[attr-defined]
            if source == "news_sync" and dataset == "symbol_news":
                note(symbol, entry.fetched_at)
        for symbol, items in self.news_items.items():  # type: ignore[attr-defined]
            for item in items:
                note(symbol, item.available_at or item.retrieved_at)
        return out

    async def feed_states(self) -> list[FeedState]:
        return list(self._nm_states().values())

    async def save_feed_state(self, state: FeedState) -> None:
        enforce_column_limits(NewsFeedStateRow, state.model_dump())
        self._nm_states()[state.url] = state

    async def feed_news_counts(self, since: datetime, until: datetime) -> dict[str, int]:
        seen: dict[str, set[str]] = {}
        for i in self._nm_feed().values():
            if since <= i.available_at < until:
                seen.setdefault(i.source, set()).add(i.headline_hash)
        return {source: len(hashes) for source, hashes in seen.items()}

    async def news_universe_names(self) -> dict[str, str]:
        names: dict[str, str] = {}
        newest: dict[str, date] = {}
        for row in self._market_rows(None, None):  # type: ignore[attr-defined]
            if row.name and (row.symbol not in newest or row.trading_date > newest[row.symbol]):
                newest[row.symbol] = row.trading_date
                names[row.symbol] = row.name
        for item in self.etf_days.values():  # type: ignore[attr-defined]
            if item.name and item.symbol not in names:
                names[item.symbol] = item.name
        return names

    async def purge_news_before(self, before: datetime) -> dict[str, int]:
        feed = self._nm_feed()
        stale = [k for k, i in feed.items() if i.published_at < before]
        for key in stale:
            del feed[key]
        return {"news_feed_items": len(stale)}
