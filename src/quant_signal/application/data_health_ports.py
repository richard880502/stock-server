"""What the data-health report reads from storage (one grouped query per table)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol


@dataclass(frozen=True)
class Measure:
    """How to count "what arrived for day D" from what is stored.

    ``kind``:
    - ``day``: rows of ``table`` grouped by ``column`` (a date, or with ``timestamp`` a
      timestamptz bucketed by Taipei day);
    - ``period``: rows grouped by the ``period_columns`` (monthly / quarterly datasets);
    - ``coverage``: ``fetch_coverage`` records of ``coverage`` = (source, dataset) whose status
      is in ``statuses``, grouped by the Taipei day they were fetched (for feeds that keep no
      row per day). A collector for which an empty list is a legitimate answer (ex-rights,
      risk flags) also counts its ``empty`` records as collected.

    ``distinct`` counts distinct values of one column instead of rows (tables that keep
    revisions); ``nonzero`` counts only rows where that column is not zero (flows that are
    stored as 0 when the exchange had not published them yet); ``where`` are equality filters.

    ``settles`` marks a table too large to recount in full for every report (minute bars: half
    a million rows a trading day, kept indefinitely). Its past days are counted once and the
    counts reused; only today is counted every time. See ``health_repository``.
    """

    kind: Literal["day", "period", "coverage"]
    table: str | None = None
    column: str | None = None
    timestamp: bool = False
    distinct: str | None = None
    nonzero: str | None = None
    where: tuple[tuple[str, str | bool | int], ...] = ()
    period_columns: tuple[str, ...] = ()
    coverage: tuple[str, str] | None = None
    statuses: tuple[str, ...] = ("ok",)
    settles: bool = False


@dataclass
class DailySeries:
    """Counts per day for one measure, over the queried range only."""

    counts: dict[date, int] = field(default_factory=dict)
    # Oldest / newest stored day over the whole table, filled when the range had no rows
    # (so a dataset that stopped long ago is still seen as stopped, not as never collected).
    earliest_any: date | None = None
    latest_any: date | None = None


@dataclass
class PttDay:
    runs: int = 0
    requests: int = 0
    blocked: int = 0
    failed: int = 0


@dataclass
class FeedFact:
    source: str
    url: str
    last_status: str | None
    last_http: int | None
    requests_day: date | None
    requests_count: int
    blocked_until: datetime | None
    error_streak: int
    last_ok_at: datetime | None


@dataclass
class SourceFacts:
    # fetch_coverage source -> Taipei day -> (ok records, empty records)
    coverage: dict[str, dict[date, tuple[int, int]]] = field(default_factory=dict)
    # Taipei day -> (completed, failed) symbol sync jobs
    sync_jobs: dict[date, tuple[int, int]] = field(default_factory=dict)
    ptt: dict[date, PttDay] = field(default_factory=dict)
    ptt_blocked_until: datetime | None = None
    feeds: list[FeedFact] = field(default_factory=list)
    llm_requests: dict[date, int] = field(default_factory=dict)


class HealthRepository(Protocol):
    async def health_daily_counts(
        self, measures: Mapping[str, Measure], start: date, end: date
    ) -> dict[str, DailySeries]:
        """Per measure, rows per day for ``start <= day <= end`` (grouped, one query each)."""
        ...

    async def health_period_counts(
        self, measures: Mapping[str, Measure], since: date
    ) -> dict[str, dict[str, int]]:
        """Per measure, rows per period label for the periods starting at or after ``since``."""
        ...

    async def health_closed_days(self, start: date, end: date) -> set[date]:
        """Past days on which both exchanges' whole-market price fetch AND the futures
        exchange's fetch were each recorded as ``empty`` after the day was over: positive
        evidence of a session that did not trade (typhoon etc.)."""
        ...

    async def health_source_facts(
        self, start: date, end: date, today: date, sources: Collection[str]
    ) -> SourceFacts:
        """Per-source request and outcome records between ``start`` and ``end`` (Taipei days);
        coverage records only of the given ``sources``."""
        ...
