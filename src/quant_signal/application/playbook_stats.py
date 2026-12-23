"""The playbook's historical statistics (spec section 4), worked out in the backtests worker.

Each active or shadow rulebook is replayed once per key (rulebook, version, spec hash, factor
study batch, ``STATS_VERSION``) over the strategy lab's stored history: ranks from the stored
snapshots, returns from the lab's ``Market``, the market rule from the index closes. All
rulebooks still to do share one pass over the sample dates, which keeps only ranks and the
liquid symbols of each date. Nothing is stored unless that pass completes: when the stored
history is replaced under it, or the market opens, the next round starts over.
"""

from __future__ import annotations

import asyncio
import logging
import time
from bisect import bisect_right
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import numpy as np

from quant_signal.application.holders_data import trading_session_open
from quant_signal.application.playbook import (
    liquid_symbols,
    packaged_rulebooks,
    rank_setup,
    review_days,
    review_known_on,
)
from quant_signal.application.strategy_lab import (
    Market,
    MarketCache,
    PanelUnavailable,
    load_market,
    panel_state,
)
from quant_signal.domain.playbook import OddsSet, PlaybookStats, Rulebook
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.market_position import unbroken_tail
from quant_signal.quant.paper_calendar import trading_days_between
from quant_signal.quant.playbook_odds import evidence_grade, summarize, with_baseline
from quant_signal.quant.playbook_replay import History
from quant_signal.quant.playbook_replay import replay as replay_rulebook
from quant_signal.quant.strategy_panel import decode_day

logger = logging.getLogger(__name__)

COMPUTED_STATUSES = ("active", "shadow")


class _Postponed(Exception):
    """Not now: give up without storing anything; a later round tries again."""


@dataclass
class _Inputs:
    """What one rulebook's replay needs from the sample dates."""

    rulebook: Rulebook
    exposure: np.ndarray  # of the market rule per session; nan: it cannot be told yet
    ranks: dict[str, dict[date, dict[str, int]]] = field(default_factory=dict)
    avoided: dict[date, frozenset[str]] = field(default_factory=dict)
    universe: dict[date, tuple[str, ...]] = field(default_factory=dict)


async def _pending(
    repository: Any, rulebooks: Sequence[Rulebook], batch: Any
) -> list[Rulebook]:
    out = []
    for rulebook in rulebooks:
        if rulebook.status not in COMPUTED_STATUSES:
            continue
        stored = await repository.get_playbook_stats(
            rulebook.id, rulebook.version, rules.spec_hash(rulebook), batch
        )
        if stored is None:
            out.append(rulebook)
    return out


async def _exposure(
    repository: Any, rulebook: Rulebook, sessions: Sequence[date]
) -> np.ndarray | None:
    """The market rule per session, as the daily verdicts read it; None while the index
    closes do not reach the last session."""
    rule = rulebook.market
    index = rules.market_index(rule)
    if index is None:
        return rules.exposure_by_session(rule, np.ones(len(sessions)))
    history = unbroken_tail(
        [
            (row.trading_date, row.close)
            for row in await repository.list_index_closes(index, end=sessions[-1])
        ]
    )
    if not history or history[-1][0] < sessions[-1]:
        return None
    days = [day for day, _ in history]
    values = rules.exposure_by_session(rule, [close for _, close in history])
    first_known = max(rules.min_history(rule) - 1, 0)
    out = np.full(len(sessions), np.nan)
    for position, day in enumerate(sessions):
        at = bisect_right(days, day) - 1
        if at >= first_known:
            out[position] = values[at]
    return out


def _add_day(todo: Sequence[_Inputs], day: date, payload: bytes, known: set[str]) -> None:
    """Keep the ranks and liquid symbols of one stored snapshot; the rows are dropped.
    ``known`` are the rulebooks (ids with version) whose market rule can be told that day."""
    rows = decode_day(payload)
    flags = {row.symbol: row.flags for row in rows}
    for inputs in todo:
        rulebook = inputs.rulebook
        if f"{rulebook.id}/{rulebook.version}" not in known:
            continue
        for setup in rulebook.setups:
            ranked = rank_setup(rulebook, setup, rows)
            inputs.ranks.setdefault(setup.key, {})[day] = {
                symbol: rank for symbol, rank in ranked.items() if rank <= setup.keep_top
            }
        # Only the avoid rules the win rate is computed with (``margin_crowded_weak`` is
        # shown as not included in it).
        listed = {s for setup in rulebook.setups for s in inputs.ranks[setup.key][day]}
        inputs.avoided[day] = frozenset(
            symbol
            for symbol in listed
            if any(
                rules.avoid_holds(rule, flags=flags[symbol], crowded_weak=None)
                for rule in rulebook.avoid
            )
        )
        inputs.universe[day] = tuple(liquid_symbols(rulebook, rows))


def replay_history(
    inputs: _Inputs, sessions: Sequence[date], returns: Mapping[str, np.ndarray]
) -> History:
    """What the replay of one rulebook reads. The lab's sessions are the days both markets
    published completely, so one of them may stand for more than one trading day."""
    return History(
        sessions=sessions,
        returns=returns,
        exposure=inputs.exposure[: len(sessions)],
        ranks=inputs.ranks,
        avoided=inputs.avoided,
        known_on=review_known_on(sessions),
        spans=[1]
        + [
            max(trading_days_between(before, day), 1)
            for before, day in zip(sessions, sessions[1:], strict=False)
        ],
    )


def _odds_sets(
    inputs: _Inputs, market: Market, *, ignore_market: bool
) -> dict[str, tuple[Any, str | None]]:
    """(odds, evidence grade) per setup key of one replay."""
    rulebook = inputs.rulebook
    trades = with_baseline(
        replay_rulebook(
            rulebook,
            replay_history(inputs, market.sessions, market.daily),
            ignore_market=ignore_market,
        ),
        market.sessions,
        market.daily,
        inputs.universe,
        rulebook.cost,
    )
    out = {}
    for setup in rulebook.setups:
        odds = summarize(
            [trade for trade in trades if trade.setup == setup.key],
            designed_on=rulebook.designed_on,
        )
        out[setup.key] = (odds, evidence_grade(odds, rulebook.gate))
    return out


async def compute_playbook_stats(
    repository: Any,
    *,
    cache: MarketCache,
    rulebooks: Sequence[Rulebook] | None = None,
    release: Callable[[], Awaitable[None]] | None = None,
    queued_first: Callable[[], Awaitable[None]] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Store the statistics still missing for the current history; how many were stored.

    ``release`` ends the database transaction and ``queued_first`` runs whatever strategy-lab
    work is waiting; both are awaited between sample dates."""
    if trading_session_open(clock()):
        return 0
    state = await panel_state(repository)
    if not state.available or state.report is None:
        return 0
    report, batch = state.report, state.report.id
    todo = await _pending(
        repository, packaged_rulebooks() if rulebooks is None else rulebooks, batch
    )
    if not todo:
        return 0

    paused = 0.0

    async def pause() -> None:
        nonlocal paused
        since = time.monotonic()
        if release is not None:
            await release()
        if queued_first is not None:
            await queued_first()
        await asyncio.sleep(0)
        paused += time.monotonic() - since
        if trading_session_open(clock()):
            raise _Postponed("the market has opened")

    def elapsed(since: float, paused_before: float) -> float:
        return time.monotonic() - since - (paused - paused_before)

    try:
        started = time.monotonic()
        days = await repository.panel_days(batch)
        market = cache.get(batch)
        if market is None or list(market.days) != days:
            market = await load_market(repository, report, days)
            cache.put(market)

        inputs: list[_Inputs] = []
        for rulebook in todo:
            exposure = await _exposure(repository, rulebook, market.sessions)
            if exposure is None:
                logger.info("playbook stats %s: index closes not up to date", rulebook.id)
                continue
            inputs.append(_Inputs(rulebook, exposure))
        if not inputs:
            return 0

        # The newest sample date may be the middle of a week, which is not a review day.
        reviews = set(review_days(market.sessions))
        position = {day: index for index, day in enumerate(market.sessions)}
        for day in days:
            if day not in reviews:
                continue
            known = {
                f"{item.rulebook.id}/{item.rulebook.version}"
                for item in inputs
                if np.isfinite(item.exposure[position[day]])
            }
            if not known:
                continue
            await pause()
            payload = await repository.load_panel_day(batch, day)
            if payload is None:
                raise _Postponed("the stored history was replaced")
            await asyncio.to_thread(_add_day, inputs, day, payload, known)
            del payload
        shared = elapsed(started, 0.0)

        results: list[PlaybookStats] = []
        for item in inputs:
            rulebook = item.rulebook
            own = 0.0
            replays = []
            for ignore_market in (False, True):
                await pause()
                since, paused_before = time.monotonic(), paused
                replays.append(
                    await asyncio.to_thread(
                        _odds_sets, item, market, ignore_market=ignore_market
                    )
                )
                own += elapsed(since, paused_before)
            normal, ignored = replays
            results.append(
                PlaybookStats(
                    rulebook_id=rulebook.id,
                    version=rulebook.version,
                    spec_hash=rules.spec_hash(rulebook),
                    batch=batch,
                    setups={
                        setup.key: OddsSet(
                            setup=setup.key,
                            label=setup.label,
                            normal=normal[setup.key][0],
                            market_ignored=ignored[setup.key][0],
                            evidence_grade=normal[setup.key][1],
                        )
                        for setup in rulebook.setups
                    },
                    computed_at=clock(),
                    seconds=round(shared + own, 3),
                )
            )
    except (_Postponed, PanelUnavailable) as reason:
        logger.info("playbook stats postponed: %s", reason)
        return 0

    for stats in results:
        await repository.save_playbook_stats(stats)
        logger.info(
            "playbook stats %s v%d computed in %.1fs",
            stats.rulebook_id,
            stats.version,
            stats.seconds,
        )
    return len(results)
