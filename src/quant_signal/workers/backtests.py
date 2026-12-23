from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, time

from quant_signal.application.playbook_stats import compute_playbook_stats
from quant_signal.application.strategy_lab import MarketCache, run_next_strategy, warm_market
from quant_signal.backtest import BacktestEngine
from quant_signal.domain.models import Bar
from quant_signal.infrastructure.db import PostgresQuantRepository, session_factory
from quant_signal.live_bar import (
    EX_RIGHTS_NOTE,
    TAIPEI,
    build_provisional_bar,
    ex_rights_suspected,
    provisional_factor,
)
from quant_signal.settings import get_settings

logger = logging.getLogger(__name__)


async def live_today_bar(repository, spec, bars: list[Bar], as_of: datetime):
    """Provisional bar for today (Taipei), ``(None, note)`` when unsafe, or None.

    Never touches Shioaji: reads only the minute bars and latest reference price the
    ingest service stored, up to the job's request time ``as_of``.
    """
    if not spec.include_live_today:
        return None
    today = as_of.astimezone(TAIPEI).date()
    if spec.end < today or any(
        b.trading_date == today and b.source != "synthetic_demo" for b in bars
    ):
        return None
    since = datetime.combine(today, time.min, TAIPEI)
    try:
        minutes = await repository.list_minute_bars(spec.symbol, since=since, until=as_of)
        latest = (await repository.latest_quotes([spec.symbol])).get(spec.symbol.upper())
    except Exception:
        logger.warning("live minutes unavailable for %s", spec.symbol, exc_info=True)
        return None
    official = [b for b in bars if b.source != "synthetic_demo"]
    if not official:
        return None  # No base to continue from.
    previous = official[-1]
    today_reference = (
        latest.reference
        if latest is not None and latest.trade_time.astimezone(TAIPEI).date() == today
        else None
    )
    factor = provisional_factor(previous.adjustment_factor, previous.close, today_reference)
    built = build_provisional_bar(
        spec.symbol, today, minutes, as_of=as_of, adjustment_factor=factor or 1.0
    )
    if built is None or factor is None:
        return None
    if today_reference is None and ex_rights_suspected(built[0], previous.close):
        # No reference price to correct an apparent ex-date: leave today out.
        return None, EX_RIGHTS_NOTE
    return built


async def process_once() -> bool:
    async with session_factory() as session:
        repository = PostgresQuantRepository(session)
        job = await repository.claim_next_backtest_job()
        if job is None:
            return False
        try:
            bars = await repository.list_bars(job.spec.symbol, end=job.spec.end)
            provisional_at = None
            live = await live_today_bar(repository, job.spec, bars, job.created_at)
            provisional_note = None
            if live is not None and live[0] is None:
                provisional_note = live[1]
            elif live is not None:
                bars = [*bars, live[0]]
                provisional_at = live[1]
            benchmark_bars = (
                await repository.list_bars(job.spec.benchmark, end=job.spec.end)
                if job.spec.benchmark
                else None
            )
            market_observations = (
                await repository.list_market_observations(
                    job.spec.market,
                    end=job.spec.end,
                )
                if job.spec.market
                else None
            )
            institutional_flows = (
                await repository.list_institutional_flows(
                    job.spec.symbol,
                    end=job.spec.end,
                )
                if job.spec.use_chip_filter
                else None
            )
            branch_flows = (
                await repository.list_broker_branch_flows(
                    job.spec.symbol,
                    end=job.spec.end,
                )
                if job.spec.use_chip_filter
                else None
            )
            report = BacktestEngine().run(
                bars,
                job.spec,
                benchmark_bars=benchmark_bars,
                provisional_as_of=provisional_at,
                provisional_note=provisional_note,
                market_observations=market_observations,
                institutional_flows=institutional_flows,
                branch_flows=branch_flows,
            )
            await repository.complete_backtest_job(job.id, report)
            logger.info("completed backtest %s", job.id)
        except Exception as exc:
            logger.exception("backtest %s failed", job.id)
            await repository.fail_backtest_job(job.id, str(exc))
        return True


# The strategy lab's prices of the current history, kept between runs of this process.
_market_cache = MarketCache()
WARM_EVERY_SECONDS = 300.0


async def process_strategy_once() -> bool:
    """Put stuck strategy-lab runs back, then run the oldest queued one (see
    ``application/strategy_lab``); True when a run was processed."""
    async with session_factory() as session:
        repository = PostgresQuantRepository(session)
        return await run_next_strategy(repository, release=session.rollback, cache=_market_cache)


async def warm_strategy_market() -> None:
    """Read the current history's prices before anyone waits for them (after a restart or a
    new factor study the first backtest would otherwise spend most of its time on this)."""
    try:
        async with session_factory() as session:
            if await warm_market(PostgresQuantRepository(session), _market_cache):
                logger.info("strategy lab: prices of the current history loaded")
    except Exception:
        logger.warning("strategy lab: could not load the prices ahead of time", exc_info=True)


async def _run_queued_strategies() -> None:
    while await process_strategy_once():
        pass


async def refresh_playbook_stats() -> None:
    """Work out the playbook's missing historical statistics; queued strategy-lab runs go
    first, also between its sample dates. A failure is only logged."""
    try:
        if not get_settings().playbook_enabled:
            return
        async with session_factory() as session:
            await compute_playbook_stats(
                PostgresQuantRepository(session),
                cache=_market_cache,
                release=session.rollback,
                queued_first=_run_queued_strategies,
            )
    except Exception:
        logger.exception("playbook statistics failed, trying again later")


async def process_all_once() -> bool:
    """One pass over both queues: a single-symbol backtest and a strategy-lab run."""
    single = await process_once()
    strategy = await process_strategy_once()
    return single or strategy


async def _single_forever(poll_seconds: float) -> None:
    while True:
        try:
            processed = await process_once()
        except Exception:
            # Must not end the other queue's loop: that would cancel a job it is in the
            # middle of and leave it "running" for good.
            logger.exception("single-symbol backtest queue: pass failed, trying again")
            processed = False
        if not processed:
            await asyncio.sleep(poll_seconds)


async def _strategy_forever(poll_seconds: float) -> None:
    loop = asyncio.get_running_loop()
    warmed_at: float | None = None
    while True:
        try:
            processed = await process_strategy_once()
        except Exception:
            logger.exception("strategy lab queue: pass failed, trying again")
            processed = False
        if processed:
            continue
        if warmed_at is None or loop.time() - warmed_at >= WARM_EVERY_SECONDS:
            await warm_strategy_market()
            await refresh_playbook_stats()
            warmed_at = loop.time()
        await asyncio.sleep(poll_seconds)


async def run_backtests_forever() -> None:
    """The two queues side by side, so a single-symbol backtest never waits for a strategy
    run (which reads the whole market's history) to finish."""
    poll = get_settings().backtest_poll_seconds
    await asyncio.gather(_single_forever(poll), _strategy_forever(poll))


async def run_forever() -> None:
    """Run queued backtests. Market data is written only by the ingest service."""
    await run_backtests_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(process_all_once() if args.once else run_forever())


if __name__ == "__main__":
    main()
