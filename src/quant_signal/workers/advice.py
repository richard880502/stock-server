"""AI advice review job loop, run as its own task inside the ingest service.

Every 30 minutes, outside the trading session, it measures stored AI advice against the
prices we already hold (``AdviceReconciler``). DB only: no network, no model calls. A failure
is logged and retried on the next round; it never touches the price sync or the collector.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from quant_signal.application.advice_reconcile import AdviceReconciler
from quant_signal.quant.paper_calendar import matcher_open
from quant_signal.workers.news import repository_scope

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 30 * 60
SESSION_RECHECK_SECONDS = 60  # while the session is open, look again soon


async def tick(now: datetime | None = None, *, open_repo=repository_scope) -> bool:
    """One round; returns False when skipped because the session is open."""
    now = now or datetime.now(UTC)
    if matcher_open(now):
        return False
    async with open_repo() as repository:
        stats = await AdviceReconciler(repository).run(now)
    logger.info("advice review: %s", stats)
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
            # Usually migrations not applied yet; try again next round.
            logger.exception("advice review tick failed")
        await asyncio.sleep(pause)
