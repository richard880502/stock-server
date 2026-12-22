"""Stores each trading day's whole-market snapshot, one request set per day."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from quant_signal.application.data_sync import (
    EMPTY_RETRY_AFTER,
    DataSyncReport,
    _fetched_after,
    _retry_empty,
)
from quant_signal.application.publication_time import (
    ETF_DAILY_PUBLISHED,
    publication_moment,
    stamp_available_at,
)
from quant_signal.domain.etf import EtfDay
from quant_signal.domain.models import FetchCoverage, InstitutionalFlow, MarketStockDay
from quant_signal.quant.paper_calendar import in_session, is_trading_day

logger = logging.getLogger(__name__)

MARKET_STOCK_DATASET = "market_stock_day"
# Own coverage dataset: ETF rows never change which days count as fetched for stocks.
ETF_DAY_DATASET = "etf_day"
# Days whose stock rows are already stored get their ETF rows by one extra request per
# market and day, at most this many per run, newest first. Days fetched by the stock loop
# carry their ETF rows in the same payload and are not limited by it.
ETF_BACKFILL_DAYS = 10
ETF_BACKFILL_WINDOW_DAYS = 21
MarketCode = Literal["TW", "TWO"]
TAIPEI = ZoneInfo("Asia/Taipei")


class MarketSnapshotProvider(Protocol):
    async def fetch_market_stock_day(self, trading_date: date) -> list[MarketStockDay]: ...


class MarketSnapshotRepository(Protocol):
    async def upsert_market_stock_days(self, rows: list[MarketStockDay]) -> int: ...

    async def upsert_etf_days(self, rows: list[EtfDay]) -> int: ...

    async def upsert_institutional_flows(self, flows: list[InstitutionalFlow]) -> int: ...

    async def list_fetch_coverage(
        self, source: str, dataset: str, symbol: str, periods: list[str]
    ) -> dict[str, FetchCoverage]: ...

    async def record_fetch_coverage(self, entries: list[FetchCoverage]) -> None: ...


class EtfSnapshotProvider(Protocol):
    """What a provider adds to ``MarketSnapshotProvider`` to supply ETF rows."""

    async def fetch_market_day_rows(
        self,
        trading_date: date,
        *,
        flow_sink: Callable[[list[InstitutionalFlow]], Awaitable[object]] | None = None,
    ) -> tuple[list[MarketStockDay], list[EtfDay]]: ...

    async def fetch_market_etf_day(self, trading_date: date) -> list[EtfDay]: ...


class IncompleteMarketDay(Exception):
    """Stock rows came back without the institutional or the credit report."""


def _missing_report(rows: list[MarketStockDay]) -> str | None:
    """Which companion report a day's rows lack entirely, or ``None``."""
    if all(row.foreign_net is None for row in rows):
        return "institutional"
    if all(row.margin_balance is None for row in rows):
        return "credit"
    return None


class MarketSnapshotSyncService:
    """Fetches only the weekdays not yet stored after they ended.

    A day fetched on the day itself is refetched the next day, because the
    exchanges publish institutional and credit reports after the close.
    Holidays are recorded as empty so they are asked for once. An empty day the
    ``sibling`` exchange (``(source, market)``, same trading calendar) has rows for is not
    a holiday but a failed fetch, and is retried with a backoff (see ``_retry_empty``).
    """

    def __init__(
        self,
        repository: MarketSnapshotRepository,
        provider: MarketSnapshotProvider,
        *,
        market: Literal["TW", "TWO"],
        source: str,
        sibling: tuple[str, MarketCode] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.provider = provider
        self.market = market
        self.source = source
        self.sibling = sibling
        self._clock = clock or (lambda: datetime.now(UTC))
        # Providers that cannot supply ETF rows (test doubles) simply skip the ETF part.
        self._etf_provider: EtfSnapshotProvider | None = (
            provider if supports_etfs(provider) else None  # type: ignore[assignment]
        )

    async def sync(
        self,
        *,
        start: date,
        end: date,
        on_progress: Callable[[], Awaitable[None]] | None = None,
        progress_every: int = 40,
        backfill_etfs: bool = True,
        record_empty: bool = True,
        require_complete: bool = False,
    ) -> DataSyncReport:
        """``record_empty=False``: a day answered without rows stores and records nothing
        (see ``record_empty_day``). ``require_complete=True``: rows without any flows or
        any credit balance raise ``IncompleteMarketDay`` before anything is written.
        """
        started_at = self._clock()
        weekdays = [
            start + timedelta(days=offset)
            for offset in range((end - start).days + 1)
            if (start + timedelta(days=offset)).weekday() < 5
        ]
        pending = await pending_snapshot_days(
            self.repository,
            source=self.source,
            market=self.market,
            sibling=self.sibling,
            weekdays=weekdays,
            now=started_at,
        )
        stored = 0
        etf_stored = 0
        # Newest first: if the run is cut short, the most useful days exist.
        for index, day in enumerate(sorted(pending, reverse=True), start=1):
            etfs: list[EtfDay] | None = None
            held: list[InstitutionalFlow] = []
            if self._etf_provider is not None:
                # The same T86 / dailyTrade download also yields every stock's gross flows.
                # A day that may be rejected holds its flows back until it is accepted.
                async def hold(flows: list[InstitutionalFlow], into=held) -> None:
                    into.extend(flows)

                rows, etfs = await self._etf_provider.fetch_market_day_rows(
                    day,
                    flow_sink=hold
                    if require_complete
                    else self.repository.upsert_institutional_flows,
                )
            else:
                rows = await self.provider.fetch_market_stock_day(day)
            if not rows and not record_empty:
                continue
            if require_complete and rows and (missing := _missing_report(rows)):
                raise IncompleteMarketDay(f"{self.market} {day}: no {missing} data")
            if held:
                await self.repository.upsert_institutional_flows(held)
            stored += await self.repository.upsert_market_stock_days(rows)
            # ETFs first: the stock coverage marks the day as done, and a run cut short
            # between the two writes would otherwise never fetch an old day's ETFs again.
            if etfs is not None:
                etf_stored += await self._store_etfs(day, etfs)
            await self._record_stock_day(day, len(rows))
            if on_progress is not None and index % progress_every == 0 and index < len(pending):
                # Lets derived data (the market score) appear while a long fill is still running.
                await on_progress()
            if index % 20 == 0:
                logger.info(
                    "%s market snapshot: %s/%s days (%s)",
                    self.market,
                    index,
                    len(pending),
                    day,
                )
        # ``backfill_etfs=False``: only the pending days' own downloads are requested.
        backfilled = (
            await self._backfill_etfs(end=end, now=started_at) if backfill_etfs else (0, 0)
        )
        notes = ["Whole-market official quotes, institutional flows and credit balances."]
        if self._etf_provider is not None:
            notes.append(
                f"ETF quotes: {etf_stored + backfilled[1]} rows "
                f"({backfilled[0]} extra day requests)."
            )
        return DataSyncReport(
            provider=self.source,
            started_at=started_at,
            completed_at=self._clock(),
            requested_start=start,
            requested_end=end,
            bars_received=0,
            bars_inserted=0,
            market_observations_inserted=stored,
            periods_fetched=len(pending),
            periods_skipped=len(weekdays) - len(pending),
            notes=notes,
        )

    async def record_empty_day(self, day: date) -> None:
        """Record ``day`` as a holiday, with the coverage ``sync`` writes for one."""
        await self._record_stock_day(day, 0)
        if self._etf_provider is not None:
            await self._store_etfs(day, [])

    async def _record_stock_day(self, day: date, row_count: int) -> None:
        await self.repository.record_fetch_coverage(
            [
                FetchCoverage(
                    source=self.source,
                    dataset=MARKET_STOCK_DATASET,
                    symbol=self.market,
                    period=day.isoformat(),
                    status="ok" if row_count else "empty",
                    row_count=row_count,
                    fetched_at=self._clock(),
                )
            ]
        )

    # --- ETFs ----------------------------------------------------------------------

    async def _store_etfs(self, day: date, etfs: list[EtfDay]) -> int:
        """Store one day's ETF rows (stamped like every official daily row) and record it."""
        fetched_at = self._clock()
        stamp = stamp_available_at(publication_moment(day, ETF_DAILY_PUBLISHED), fetched_at)
        rows = [item.model_copy(update={"available_at": stamp}) for item in etfs]
        written = await self.repository.upsert_etf_days(rows)
        await self.repository.record_fetch_coverage(
            [
                FetchCoverage(
                    source=self.source,
                    dataset=ETF_DAY_DATASET,
                    symbol=self.market,
                    period=day.isoformat(),
                    status="ok" if rows else "empty",
                    row_count=len(rows),
                    fetched_at=fetched_at,
                )
            ]
        )
        return written

    async def _backfill_etfs(self, *, end: date, now: datetime) -> tuple[int, int]:
        """``(requests made, rows stored)`` for recent days whose stock rows exist already.

        Bounded (``ETF_BACKFILL_DAYS`` per run, a 3-week window), newest first, resumable
        through the ``etf_day`` coverage, and never during the trading session. Only days
        the stock coverage says traded are asked for, so holidays cost nothing.
        """
        provider = self._etf_provider
        if provider is None:
            return 0, 0
        days = await pending_etf_days(
            self.repository, source=self.source, market=self.market, end=end, now=now
        )
        requests = rows = 0
        for day in days[:ETF_BACKFILL_DAYS]:
            requests += 1
            rows += await self._store_etfs(day, await provider.fetch_market_etf_day(day))
        if requests:
            logger.info("%s ETF backfill: %s day(s), %s rows", self.market, requests, rows)
        return requests, rows


def supports_etfs(provider: object) -> bool:
    """Whether a market sync with ``provider`` stores ETF rows (the real exchange providers do)."""
    return hasattr(provider, "fetch_market_day_rows") and hasattr(provider, "fetch_market_etf_day")


async def pending_etf_days(
    repository: MarketSnapshotRepository,
    *,
    source: str,
    market: MarketCode,
    end: date,
    now: datetime,
) -> list[date]:
    """Days the ETF backfill still has to ask for, newest first (it takes the first
    ``ETF_BACKFILL_DAYS`` per run).

    Trading days of the 3-week window ending at ``end`` (today only once its report is
    out, from 15:00 Taipei) whose stock rows are stored (stock coverage ``ok``) and whose
    ``etf_day`` coverage is missing, or ``empty`` and older than ``EMPTY_RETRY_AFTER``.
    Nothing during the trading session. Coverage reads only, no exchange request.
    """
    if in_session(now):
        return []
    local_now = now.astimezone(TAIPEI)
    first = max(end - timedelta(days=ETF_BACKFILL_WINDOW_DAYS), date.min)
    days = [
        first + timedelta(days=offset)
        for offset in range((end - first).days + 1)
        if is_trading_day(first + timedelta(days=offset))
        and first + timedelta(days=offset) <= local_now.date()
    ]
    # Today's report is not out before the evening publication window.
    if days and days[-1] == local_now.date() and local_now.time() < time(15, 0):
        days.pop()
    if not days:
        return []
    periods = [day.isoformat() for day in days]
    coverage = await repository.list_fetch_coverage(source, ETF_DAY_DATASET, market, periods)
    stock_coverage = await repository.list_fetch_coverage(
        source, MARKET_STOCK_DATASET, market, periods
    )
    pending: list[date] = []
    for day in sorted(days, reverse=True):
        entry = coverage.get(day.isoformat())
        if entry is not None and (
            entry.status == "ok" or now - entry.fetched_at < EMPTY_RETRY_AFTER
        ):
            continue
        stocks = stock_coverage.get(day.isoformat())
        if stocks is None or stocks.status != "ok":
            continue  # not stored as a trading day (yet): the stock loop owns it
        pending.append(day)
    return pending


async def pending_snapshot_days(
    repository: MarketSnapshotRepository,
    *,
    source: str,
    market: MarketCode,
    sibling: tuple[str, MarketCode] | None,
    weekdays: list[date],
    now: datetime,
    repairs_only: bool = False,
) -> list[date]:
    """Weekdays to (re)fetch: not fetched after they ended, or a suspicious ``empty``.

    ``repairs_only`` returns just the suspicious empties (what the worker's repair check
    looks for; the ordinary pending days are the daily refresh's business).
    """
    periods = [day.isoformat() for day in weekdays]
    coverage = await repository.list_fetch_coverage(source, MARKET_STOCK_DATASET, market, periods)
    sibling_coverage = (
        await repository.list_fetch_coverage(sibling[0], MARKET_STOCK_DATASET, sibling[1], periods)
        if sibling is not None
        else {}
    )
    pending: list[date] = []
    for day in weekdays:
        entry = coverage.get(day.isoformat())
        if _retry_empty(entry, sibling_coverage.get(day.isoformat()), day, now):
            pending.append(day)
        elif not repairs_only and not _fetched_after(entry, day):
            pending.append(day)
    return pending
