"""AI advice review and playbook record loop, run as its own task inside the ingest service.

Every 30 minutes, outside the trading session, it measures stored AI advice against the
prices we already hold (``AdviceReconciler``), then stores the playbook's day and brings its
record up to it (``PlaybookService.build_day``, ``PlaybookLedger``). DB only: no network, no
model calls. Each job has its own switch, and they fail separately: a failure is logged and
retried on the next round; it never touches the price sync or the collector.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from quant_signal.application.advice_reconcile import AdviceReconciler
from quant_signal.application.playbook import PlaybookService
from quant_signal.application.playbook_ledger import PlaybookLedger
from quant_signal.quant.paper_calendar import matcher_open
from quant_signal.settings import get_settings
from quant_signal.workers.news import repository_scope

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 30 * 60
SESSION_RECHECK_SECONDS = 60  # while the session is open, look again soon


async def _review_advice(now: datetime, open_repo) -> None:
    if not get_settings().advice_review_enabled:
        return
    async with open_repo() as repository:
        stats = await AdviceReconciler(repository).run(now)
    logger.info("advice review: %s", stats)


async def _record_playbook(now: datetime, open_repo) -> None:
    if not get_settings().playbook_enabled:
        return
    async with open_repo() as repository:
        service = PlaybookService(repository)
        days = await service.build_day(now)
        stats = await PlaybookLedger(repository).run(days, now=now)
        if stats.changed:
            # The stored day counts the record: write it again with today's trades.
            await service.build_day(now)
    logger.info("playbook record: %s", stats)


async def tick(now: datetime | None = None, *, open_repo=repository_scope) -> bool:
    """One round; returns False when skipped because the session is open."""
    now = now or datetime.now(UTC)
    if matcher_open(now):
        return False
    for name, job in (("advice review", _review_advice), ("playbook record", _record_playbook)):
        try:
            await job(now, open_repo)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Usually migrations not applied yet; try again next round.
            logger.exception("%s failed", name)
    return True


async def run_forever() -> None:
    while True:
        pause = INTERVAL_SECONDS
        try:
            if not await tick():
                pause = SESSION_RECHECK_SECONDS
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("advice tick failed")
        await asyncio.sleep(pause)
