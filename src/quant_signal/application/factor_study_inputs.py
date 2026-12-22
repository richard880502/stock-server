"""What a stored sample-date snapshot was built from, so the factor study can keep it.

Building one date's snapshot is by far the slowest part of a study run, so a snapshot is
stored with two marks and built again only when one of them no longer holds:

- its **definition** (``snapshot_definition``): the code that turns stored data into rows;
- its **input fingerprint** (``input_fingerprints``): how much data the date could see.

What is measured on the snapshots (presets, list sizes, horizons) is worked out again on
every run, so changing it needs no rebuild.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import accumulate
from typing import Any

from quant_signal.application import fundamentals_data, holders_data, short_data
from quant_signal.application.market_sync import MARKET_STOCK_DATASET
from quant_signal.application.official_queries import as_of_cutoff
from quant_signal.application.ports import QuantRepository
from quant_signal.application.screener import (
    FEED_LOOKBACK_DAYS,
    FEED_RECENT_DATES,
    feed_signature,
)
from quant_signal.application.sync_jobs import MARKET_SOURCES
from quant_signal.domain.models import MarketSession
from quant_signal.quant.screener import HISTORY_SESSIONS, METRICS, VERSION
from quant_signal.quant.strategy_panel import PANEL_FORMAT

# Bump when a date's snapshot would come out differently from the same stored data and the
# screener ``VERSION`` does not change (a fix in how a metric is read, say).
SNAPSHOT_REVISION = 1

_EXCHANGES = ("twse", "tpex")
# Input feeds whose past days are filled in gradually after they are switched on (their
# fetch-coverage source and dataset per exchange, one record per day).
# A report computed while such a feed was short has little history for the metrics that
# need it, so the study runs again once the feed has grown.
INPUT_FEEDS: tuple[tuple[str, str], ...] = (
    *((holders_data.SOURCE, holders_data.foreign_dataset(exchange)) for exchange in _EXCHANGES),
    *(
        (short_data.SOURCE, short_data.coverage_dataset("backfill", (short_data.SBL, exchange)))
        for exchange in _EXCHANGES
    ),
    # day trades are backfilled from TWSE only
    (short_data.SOURCE, short_data.coverage_dataset("backfill", (short_data.DAYTRADE, "twse"))),
    *(
        (fundamentals_data.SOURCE, fundamentals_data.valuation_dataset(exchange))
        for exchange in _EXCHANGES
    ),
)
# How far back the history of monthly revenue and financial statements is counted.
_REVENUE_MONTHS = 40
_QUARTERS = 16


def snapshot_definition() -> str:
    """A fingerprint of how a snapshot is built; a stored one made another way is not reused."""
    spec = {
        "version": VERSION,
        "revision": SNAPSHOT_REVISION,
        "format": PANEL_FORMAT,
        "history_sessions": HISTORY_SESSIONS,
        "metrics": [[metric.key, metric.kind] for metric in METRICS],
    }
    text = json.dumps(spec, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


async def input_totals(repository: QuantRepository) -> dict[str, tuple[int, datetime | None]]:
    """Per growing input, how many days it has and when it last fetched one: the side feeds
    by dataset, and each market's price history (whose old days are filled in gradually)."""
    totals = await repository.fetch_coverage_totals(list(INPUT_FEEDS))
    for market, source in MARKET_SOURCES.items():
        found = await repository.fetch_coverage_totals(
            [(source, MARKET_STOCK_DATASET)], symbol=market
        )
        totals[f"{MARKET_STOCK_DATASET}_{market}"] = found[MARKET_STOCK_DATASET]
    return totals


@dataclass(frozen=True)
class Fingerprint:
    """The inputs one sample date could see. ``depth`` is the number of price sessions it
    looks back over (at most ``HISTORY_SESSIONS``), ``digest`` sums up everything else."""

    depth: int
    digest: str

    @property
    def text(self) -> str:
        return f"{self.depth}:{self.digest}"


def gained_full_history(stored: str, current: Fingerprint) -> bool:
    """True when the snapshot was built on a short price history and the date now has the
    whole look-back: worth building again even while the history is still being filled."""
    depth = int(stored.partition(":")[0])
    return depth < HISTORY_SESSIONS <= current.depth


async def input_fingerprints(
    repository: QuantRepository,
    calendar: dict[str, list[MarketSession]],
    days: list[date],
) -> dict[date, Fingerprint]:
    """The fingerprint of each of ``days`` (ascending); ``calendar`` is the whole stored
    market calendar. Reads each source once, whatever the number of days."""
    if not days:
        return {}
    by_day: dict[date, list[int]] = {}
    for items in calendar.values():
        for item in items:
            total = by_day.setdefault(item.trading_date, [0, 0])
            total[0] += item.rows
            total[1] += int(item.reported)
    sessions = sorted(by_day)
    rows_before = list(accumulate((by_day[day][0] for day in sessions), initial=0))
    reported_before = list(accumulate((by_day[day][1] for day in sessions), initial=0))

    stats = await repository.feed_day_stats(date(1990, 1, 1), days[-1])
    stat_days = {name: [item.trading_date for item in items] for name, items in stats.items()}
    revenue = await _covered(
        repository, fundamentals_data.REVENUE_HISTORY, _months_before(days[0], days[-1])
    )
    quarters: list[str] = []
    for market in ("sii", "otc"):
        quarters += await _covered(
            repository,
            fundamentals_data.history_dataset(market),
            _quarters_before(days[0], days[-1]),
        )

    found: dict[date, Fingerprint] = {}
    for day in days:
        end = bisect_right(sessions, day)
        start = max(end - HISTORY_SESSIONS, 0)
        cutoff = as_of_cutoff(day)
        recent: dict[str, list] = {}
        depths: list[tuple[str, int]] = []
        for name, items in stats.items():
            upto = bisect_right(stat_days[name], day)
            recent[name] = [
                item
                for item in items[max(upto - FEED_RECENT_DATES - FEED_LOOKBACK_DAYS, 0) : upto]
                if item.trading_date >= day - timedelta(days=FEED_LOOKBACK_DAYS)
            ]
            seen = 0
            for index in range(upto - 1, -1, -1):
                if items[index].first_available_at <= cutoff:
                    seen += 1
                    if seen == HISTORY_SESSIONS:
                        break
            depths.append((name, seen))
        # Only the periods just before the date, whatever range was asked for.
        months = set(_months_before(day, day))
        recent_quarters = set(_quarters_before(day, day))
        spec = [
            rows_before[end] - rows_before[start],
            reported_before[end] - reported_before[start],
            feed_signature(recent, day),
            depths,
            sum(1 for period in revenue if period in months),
            sum(1 for period in quarters if period in recent_quarters),
        ]
        digest = hashlib.sha256(json.dumps(spec).encode("utf-8")).hexdigest()[:16]
        found[day] = Fingerprint(depth=end - start, digest=digest)
    return found


async def _covered(repository: Any, dataset: str, periods: list[str]) -> list[str]:
    """The ``periods`` of a fundamentals history that have been fetched with rows."""
    entries = await repository.list_fetch_coverage(fundamentals_data.SOURCE, dataset, "*", periods)
    return [period for period, entry in entries.items() if entry.status == "ok"]


def _months_before(first: date, last: date) -> list[str]:
    """Every month a date from ``first`` to ``last`` looks back on, its own not included."""
    low = first.year * 12 + first.month - 1 - _REVENUE_MONTHS
    high = last.year * 12 + last.month - 1
    return [f"{index // 12:04d}-{index % 12 + 1:02d}" for index in range(low, high)]


def _quarter(year: int, number: int) -> str:
    return f"{year}Q{number}"  # the form financial history is recorded in


def _quarters_before(first: date, last: date) -> list[str]:
    """Like ``_months_before``, in quarters."""
    low = first.year * 4 + (first.month - 1) // 3 - _QUARTERS
    high = last.year * 4 + (last.month - 1) // 3
    return [_quarter(index // 4, index % 4 + 1) for index in range(low, high)]
