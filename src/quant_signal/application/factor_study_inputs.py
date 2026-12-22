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
from datetime import date, datetime, time, timedelta
from itertools import accumulate
from typing import Protocol

from quant_signal.application import fundamentals_data, holders_data, short_data
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.factor_study_ports import FactorStudyRepository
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
SNAPSHOT_REVISION = 2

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
# Append-only inputs a snapshot reads that no feed fingerprint covers, and how many days of
# newly visible rows can still change what a date shows. Revenue trends read 40 months and the
# earnings summary several years of quarters; the others only look at recent rows.
INPUT_LOOKBACK_DAYS = {
    "risk_flags": 400,
    "insider": 400,
    "dividends": 400,
    "revenue": 1250,
    "financials": 1600,
}
# A date's data keeps arriving through the evening (margin balances, lending, late reports):
# a snapshot built before this time on the next day is never kept.
SETTLED_AT = time(8, 0)


def settled_time(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), SETTLED_AT, TAIPEI)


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


class StudyRepository(QuantRepository, FactorStudyRepository, Protocol):
    """What the study needs: the market reads plus its own store."""


async def input_fingerprints(
    repository: StudyRepository,
    calendar: dict[str, list[MarketSession]],
    days: list[date],
) -> dict[date, Fingerprint]:
    """The fingerprint of each of ``days`` (ascending); ``calendar`` is the whole stored
    market calendar. Reads each source once, whatever the number of days.

    It sees: per market the price rows, institutional reports, margin balances and newest
    publication time of the look-back; per feed the days and rows of the look-back and the
    recent publication times; per append-only input the rows that became visible.

    It does not see: a value corrected in place that keeps its publication time and row
    count (beyond what ``feed_signature`` covers for recent feed days), a restatement older
    than ``INPUT_LOOKBACK_DAYS``, or changes to the stock list and industry names. Bump
    ``SNAPSHOT_REVISION`` after repairing stored data that way.
    """
    if not days:
        return {}
    extra = await repository.study_input_stats()
    by_market = {
        market: {item.trading_date: item for item in items} for market, items in calendar.items()
    }
    sessions = sorted({day for items in by_market.values() for day in items})
    published: dict[str, tuple[list[date], list[int]]] = {}
    for name in INPUT_LOOKBACK_DAYS:
        counts = extra.published.get(name, {})
        order = sorted(counts)
        published[name] = (order, list(accumulate((counts[day] for day in order), initial=0)))

    stats = await repository.feed_day_stats(date(1990, 1, 1), days[-1])
    stat_days = {name: [item.trading_date for item in items] for name, items in stats.items()}

    found: dict[date, Fingerprint] = {}
    for day in days:
        end = bisect_right(sessions, day)
        window = sessions[max(end - HISTORY_SESSIONS, 0) : end]
        prices = []
        for market in sorted(by_market):
            held = [by_market[market][d] for d in window if d in by_market[market]]
            prices.append(
                [
                    market,
                    sum(item.rows for item in held),
                    sum(item.reported for item in held),
                    sum(extra.margin.get((market, item.trading_date), 0) for item in held),
                    max((item.available_at for item in held), default=day).isoformat(),
                ]
            )
        cutoff = as_of_cutoff(day)
        recent: dict[str, list] = {}
        depths: list[tuple[str, int, int]] = []
        for name, items in stats.items():
            upto = bisect_right(stat_days[name], day)
            recent[name] = [
                item
                for item in items[max(upto - FEED_RECENT_DATES - FEED_LOOKBACK_DAYS, 0) : upto]
                if item.trading_date >= day - timedelta(days=FEED_LOOKBACK_DAYS)
            ]
            seen = rows = 0
            for index in range(upto - 1, -1, -1):
                if items[index].first_available_at <= cutoff:
                    seen += 1
                    rows += items[index].rows
                    if seen == HISTORY_SESSIONS:
                        break
            depths.append((name, seen, rows))
        visible = []
        for name, lookback in INPUT_LOOKBACK_DAYS.items():
            order, totals = published[name]
            low = bisect_right(order, day - timedelta(days=lookback))
            visible.append((name, totals[bisect_right(order, day)] - totals[low]))
        spec = [prices, feed_signature(recent, day), depths, visible]
        digest = hashlib.sha256(json.dumps(spec).encode("utf-8")).hexdigest()[:16]
        found[day] = Fingerprint(depth=len(window), digest=digest)
    return found
