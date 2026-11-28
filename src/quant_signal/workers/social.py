"""Crowd-layer (群眾面) job loop, run as its own task inside the ingest service.

Polls once a minute; ``run_social_slot`` does network work only when a configured Taipei time
has passed (and never inside the open/close windows). A failure is logged and left for the
slot's own retry rules; it never touches the price sync or the quote collector.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from quant_signal.application.social_job import (
    OpenRepo,
    SocialConfig,
    SocialRetention,
    latest_due_slot,
    run_social_slot,
)
from quant_signal.infrastructure.providers.ptt import PttClient
from quant_signal.settings import get_settings
from quant_signal.workers.news import repository_scope

logger = logging.getLogger(__name__)
POLL_SECONDS = 60


def config_from_settings(settings) -> SocialConfig:
    return SocialConfig(
        times=settings.social_ptt_times,
        daily_budget=settings.social_ptt_daily_budget,
        interval_seconds=settings.social_ptt_request_interval_seconds,
        max_pages=settings.social_ptt_max_index_pages,
        title_retention_days=settings.social_ptt_title_retention_days,
        block_hours=settings.social_ptt_block_hours,
    )


async def tick(
    finished: set[str],
    retention: SocialRetention | None = None,
    *,
    open_repo: OpenRepo = repository_scope,
    now: datetime | None = None,
) -> None:
    settings = get_settings()
    config = config_from_settings(settings)
    now = now or datetime.now(UTC)
    if retention is not None:
        # before the enabled check: titles are purged even with the layer switched off
        try:
            await retention.maybe_purge(open_repo, config, now)
        except Exception:
            logger.exception("social ptt retention failed")
    if not settings.social_ptt_enabled:
        return
    slot = latest_due_slot(config.times, now)
    if slot is None or slot in finished:
        return
    report = await run_social_slot(open_repo, lambda gate: PttClient(gate), config, now=now)
    if report.finished:
        finished.add(slot)
        for old in [key for key in finished if key[:10] != slot[:10]]:
            finished.discard(old)


async def run_forever() -> None:
    finished: set[str] = set()
    retention = SocialRetention()
    while True:
        try:
            await tick(finished, retention)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Usually migrations not applied yet; try again next poll.
            logger.exception("social ptt tick failed")
        await asyncio.sleep(POLL_SECONDS)
