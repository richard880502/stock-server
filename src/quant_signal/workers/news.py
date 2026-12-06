"""News (消息面 / 媒體面) job loop, run as its own task inside the ingest service.

Polls once a minute and does real work only when something is due:

* the whole-feed media cycle (``MediaIngestService``): feeds every ``news_feed_poll_minutes``
  inside the Taipei window, the classification catch-up, daily aggregates, retention;
* the regulator's own RSS feeds (``RegulatorIngestService``: a few polls a day, display only);
* the per-company search slot (``run_news_slot``), a secondary source for watchlist and
  tracked symbols only, at the configured Taipei times.

Neither runs inside the open (08:55-09:10) or the close (13:20-13:40). Any failure is
logged and retried later; it never touches the price sync tasks.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from quant_signal.application.llm_analysis import _anthropic_client, create_llm_client
from quant_signal.application.news_feeds import in_blackout
from quant_signal.application.news_job import NewsRunReport, latest_due_slot, run_news_slot
from quant_signal.application.news_media import MediaIngestService
from quant_signal.application.news_sync import NewsSentimentSyncService
from quant_signal.application.regulator_feeds import RegulatorIngestService
from quant_signal.infrastructure.db import PostgresQuantRepository, session_factory
from quant_signal.infrastructure.providers.news import RssFeedProvider, SearxNgNewsProvider
from quant_signal.settings import Settings, get_settings

logger = logging.getLogger(__name__)
POLL_SECONDS = 60


@asynccontextmanager
async def repository_scope() -> AsyncIterator[PostgresQuantRepository]:
    """One short database session; closed (and rolled back if unfinished) on exit."""
    async with session_factory() as session:
        yield PostgresQuantRepository(session)


def build_llm_client(settings: Settings):
    """The headline classifier's client; ``None`` when the LLM is not configured."""
    if settings.llm_errors():
        return None
    if settings.llm_provider == "anthropic" and settings.news_anthropic_model:
        return _anthropic_client(settings, settings.news_anthropic_model)
    return create_llm_client(settings)


def build_news_service(
    settings: Settings, repository=None, *, with_feeds: bool = True
) -> NewsSentimentSyncService:
    """Per-company search service wired from settings; no LLM client when the LLM is off.

    With no ``repository`` every database phase opens its own session. Use it as
    ``async with build_news_service(...) as service`` so HTTP clients close once.
    ``with_feeds`` attaches ``NEWS_FEED_URLS`` to the old per-slot feed path; the worker turns
    it off because the media cycle reads every feed (defaults and ``NEWS_FEED_URLS``) itself.
    """
    searxng = None
    if settings.searxng_proxy_url and settings.searxng_proxy_key.get_secret_value():
        searxng = SearxNgNewsProvider(
            base_url=settings.searxng_proxy_url,
            api_key=settings.searxng_proxy_key.get_secret_value(),
        )
    urls = [url for url in settings.news_feed_urls.split(",") if url.strip()]
    return NewsSentimentSyncService(
        repository,
        build_llm_client(settings),
        repository_factory=None if repository is not None else repository_scope,
        searxng_provider=searxng,
        feed_provider=RssFeedProvider(urls) if urls and with_feeds else None,
    )


async def search_tick(attempts: dict[tuple[str, str], int]) -> NewsRunReport | None:
    settings = get_settings()
    if latest_due_slot(settings.news_sync_time, datetime.now(UTC)) is None:
        return None  # nothing due yet today: do not even build HTTP clients
    # One scope per run: HTTP clients live for the whole tick and are closed at its end.
    async with build_news_service(settings, with_feeds=False) as service:
        return await run_news_slot(
            repository_scope,
            service,
            news_time=settings.news_sync_time,
            max_symbols=settings.news_sync_max_symbols,
            now=datetime.now(UTC),
            attempts=attempts,
            delay_seconds=settings.news_sync_delay_seconds,
            backoff_hours=settings.news_feed_backoff_hours,
        )


async def tick(
    attempts: dict[tuple[str, str], int],
    media: MediaIngestService,
    regulator: RegulatorIngestService | None = None,
) -> None:
    now = datetime.now(UTC)
    if in_blackout(now):
        return
    await media.run_cycle(now)
    if regulator is not None:
        # the regulator's own feeds: separate budget, never touches the media pipeline
        await regulator.run_cycle(now)
    report = await search_tick(attempts)
    if report is not None and report.touched:
        # the search slot labels inline: its days get the same aggregate rebuild as the feeds
        await media.rebuild_daily(report.touched, datetime.now(UTC))


async def run_forever() -> None:
    attempts: dict[tuple[str, str], int] = {}
    settings = get_settings()
    provider = RssFeedProvider([])
    media = MediaIngestService(repository_scope, build_llm_client(settings), provider, settings)
    regulator = RegulatorIngestService(repository_scope, provider, settings)
    async with provider:
        while True:
            try:
                await tick(attempts, media, regulator)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Usually migrations not applied yet; try again next poll.
                logger.exception("news job tick failed")
            await asyncio.sleep(POLL_SECONDS)
