"""AI advice review and playbook record loop, run as its own task inside the ingest service.

Every 30 minutes, outside the trading session, it measures stored AI advice against the
prices we already hold (``AdviceReconciler``), stores the playbook's day and brings its record
up to it (``PlaybookService.build_day``, ``PlaybookLedger``), then orders for the site's paper
accounts what that record says (``PlaybookPaperMirror``). DB only: no network, no model calls.
Each job has its own switch, and they fail separately: a failure is logged and retried on the
next round; it never touches the price sync or the collector.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from quant_signal.application.advice_reconcile import AdviceReconciler
from quant_signal.application.playbook import PlaybookService
from quant_signal.application.playbook_ledger import PlaybookLedger
from quant_signal.application.playbook_paper import PlaybookPaperMirror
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


async def _mirror_playbook(clock: Callable[[], datetime], open_repo) -> None:
    """Takes a clock, not the tick's time: the jobs before it can run past the open, and an
    order stamped before it would then be filled at an opening price already printed."""
    settings = get_settings()
    if not (
        settings.playbook_enabled
        and settings.playbook_paper_enabled
        and settings.paper_trading_enabled
    ):
        return
    async with open_repo() as repository:
        stats = await PlaybookPaperMirror(repository, settings, clock).run(clock())
    logger.info("playbook paper: %s", stats)


async def tick(now: datetime | None = None, *, open_repo=repository_scope) -> bool:
    """One round; returns False when skipped because the session is open."""
    given = now
    now = given or datetime.now(UTC)

    def clock() -> datetime:
        return given or datetime.now(UTC)

    if matcher_open(now):
        return False
    jobs = (
        ("advice review", _review_advice, now),
        ("playbook record", _record_playbook, now),
        ("playbook paper", _mirror_playbook, clock),  # after the record: it follows today's trades
    )
    for name, job, when in jobs:
        try:
            await job(when, open_repo)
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
