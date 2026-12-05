"""Measure stored AI advice against what the stock did afterwards (DB only, no network).

For every record that still lacks a final outcome at 5 / 20 / 60 sessions, find the entry
session (the last market session at or before the record's anchor date, see ``_anchor``),
read the stock's rows on the sessions after it, and store the result through
``evaluate_outcome``. Outcomes only use sessions strictly after the entry session. Re-running
with no new data changes nothing but ``evaluated_at`` on rows that are not final yet.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.paper_market import benchmark_closes
from quant_signal.domain.advice import (
    ABANDON_AFTER_DAYS,
    HORIZONS,
    AdviceOutcome,
    AdviceRecord,
    stance_direction,
)
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.short_data import DividendEvent
from quant_signal.quant.advice_outcome import DayPrice, evaluate_outcome

log = logging.getLogger(__name__)

BATCH_RECORDS = 500  # records per page of the awaiting queue
MAX_PAGES = 40  # pages per run; the rest waits for the next run (a warning is logged)
CHUNK_RECORDS = 50  # records whose prices are read together
CALENDAR_SESSIONS = 1000  # market sessions read for the calendar
ENTRY_LOOKBACK_SESSIONS = 10  # how far back a suspended stock's last row may be
# A stock with no row on the horizon-th session (suspended, delisted) or an index close that
# never arrives is finalised with what there is once this many extra sessions have passed.
FINAL_GRACE_SESSIONS = 3
# Taiwan's daily price limit is 10%: a bigger close-to-close move means a split, a capital
# reduction or similar, so prices before and after it are not comparable.
MAX_DAILY_MOVE = 0.11


@dataclass
class ReconcileStats:
    records: int = 0  # records examined
    outcomes: int = 0  # outcome rows written (new or refreshed)
    final: int = 0  # of those, rows that are final
    skipped: int = 0  # no entry session, or no entry price for the stock
    unmeasured: int = 0  # entry known but the stock has no row after it yet
    reference_closes: int = 0  # reference_close values filled in


def _usable(row: Any) -> DayPrice | None:
    """A price row as a ``DayPrice``; high and low fall back to the close."""
    close = float(row.close or 0)
    if close <= 0:
        return None
    high = float(getattr(row, "high", 0) or 0)
    low = float(getattr(row, "low", 0) or 0)
    return DayPrice(
        day=row.trading_date,
        high=high if high > 0 else close,
        low=low if low > 0 else close,
        close=close,
    )


def _anchor(record: AdviceRecord) -> date:
    """The date the advice belongs to. A look back (``backdated``) is anchored on the date
    asked about; anything else on the Taipei date it was given, so a future ``as_of`` is
    clamped and a proposal given at 10:00 on day D (``as_of`` D-1) is not credited with D's
    morning move."""
    if record.backdated:
        return record.as_of
    return record.created_at.astimezone(TAIPEI).date()


def _discontinuous(entry: DayPrice, rows: Sequence[DayPrice]) -> bool:
    """True when a close-to-close move between consecutive measured sessions (the entry
    close to the first row included) is beyond the daily limit."""
    previous = entry.close
    for row in rows:
        if abs(row.close / previous - 1) > MAX_DAILY_MOVE:
            return True
        previous = row.close
    return False


@dataclass(frozen=True)
class _Plan:
    """One record placed on the market calendar."""

    record: AdviceRecord
    entry_index: int  # index of the entry session in the calendar


class AdviceReconciler:
    def __init__(self, repository) -> None:
        self.repository = repository

    async def run(self, now: datetime) -> ReconcileStats:
        """Page through every awaiting record whose ``as_of`` is within the last
        ``ABANDON_AFTER_DAYS`` days (older ones can never resolve and are left alone)."""
        stats = ReconcileStats()
        repo = self.repository
        since = now.astimezone(TAIPEI).date() - timedelta(days=ABANDON_AFTER_DAYS)
        calendar: list[date] | None = None
        after: tuple[date, datetime, UUID] | None = None
        for _ in range(MAX_PAGES):
            page = await repo.list_advice_awaiting_outcomes(
                horizons=HORIZONS, limit=BATCH_RECORDS, after=after, since=since
            )
            if not page:
                break
            stats.records += len(page)
            if calendar is None:
                calendar = sorted(
                    await repo.list_market_trading_dates(None, as_of=None, limit=CALENDAR_SESSIONS)
                )
            await self._run_page(page, calendar, now, stats)
            if len(page) < BATCH_RECORDS:
                break
            last = page[-1]
            after = (last.as_of, last.created_at, last.id)
        else:
            log.warning(
                "advice reconcile stopped after %d pages of %d records; the rest waits",
                MAX_PAGES,
                BATCH_RECORDS,
            )
        return stats

    async def _run_page(
        self,
        records: list[AdviceRecord],
        calendar: list[date],
        now: datetime,
        stats: ReconcileStats,
    ) -> None:
        repo = self.repository
        plans: list[_Plan] = []
        for record in records:
            index = bisect_right(calendar, _anchor(record)) - 1
            if index < 0:
                stats.skipped += 1  # before the calendar: never measurable, no reads
            elif index == len(calendar) - 1:
                stats.unmeasured += len(HORIZONS)  # no session after the entry yet, no reads
            else:
                plans.append(_Plan(record, index))
        if not plans:
            return

        stored = {
            (outcome.advice_id, outcome.horizon): outcome
            for outcome in await repo.list_advice_outcomes([p.record.id for p in plans])
        }
        benchmark = await benchmark_closes(repo, calendar[min(p.entry_index for p in plans)])
        plans.sort(key=lambda p: (p.entry_index, p.record.created_at, str(p.record.id)))
        for offset in range(0, len(plans), CHUNK_RECORDS):
            chunk = plans[offset : offset + CHUNK_RECORDS]
            await self._run_chunk(chunk, calendar, benchmark, stored, now, stats)

    async def _run_chunk(
        self,
        chunk: Sequence[_Plan],
        calendar: list[date],
        benchmark: dict[date, float],
        stored: dict[tuple, AdviceOutcome],
        now: datetime,
        stats: ReconcileStats,
    ) -> None:
        repo = self.repository
        # Only the sessions some record of the chunk needs: a record far from the others
        # does not widen the read for them.
        needed = sorted(
            {
                index
                for plan in chunk
                for index in range(
                    max(0, plan.entry_index - ENTRY_LOOKBACK_SESSIONS),
                    min(len(calendar), plan.entry_index + max(HORIZONS) + 1),
                )
            }
        )
        first, last = needed[0], needed[-1]
        symbols = sorted({p.record.symbol.upper() for p in chunk})
        prices = await self._load_prices(
            symbols, [calendar[index] for index in needed], etf_sessions=last - first + 1
        )
        events = await repo.list_dividend_events(symbols, calendar[first], calendar[last], now)
        by_symbol: dict[str, list[DividendEvent]] = {}
        for event in events:
            by_symbol.setdefault(event.symbol.upper(), []).append(event)

        written: list[AdviceOutcome] = []
        references: list[tuple[UUID, float]] = []
        for plan in chunk:
            record = plan.record
            symbol = record.symbol.upper()
            rows = prices.get(symbol, {})
            entry = self._entry_price(rows, calendar, plan.entry_index)
            if entry is None:
                stats.skipped += 1
                continue
            market_sessions = len(calendar) - 1 - plan.entry_index
            measured: list[AdviceOutcome] = []
            for horizon in HORIZONS:
                kept = stored.get((record.id, horizon))
                if kept is not None and kept.final:
                    continue
                sessions = calendar[plan.entry_index + 1 : plan.entry_index + 1 + horizon]
                window = [rows[day] for day in sessions if day in rows]
                if not window:
                    stats.unmeasured += 1
                    continue
                cash, action = self._dividends(by_symbol.get(symbol, []), entry.day, window[-1].day)
                complete = self._complete(
                    rows, calendar, plan.entry_index, horizon, window[-1].day, benchmark
                )
                outcome = evaluate_outcome(
                    advice_id=record.id,
                    horizon=horizon,
                    direction=stance_direction(record.stance),
                    stop_loss=record.stop_loss,
                    take_profit=record.take_profit,
                    entry=entry,
                    window=window,
                    # Not complete yet: one session short keeps the row open (final=False).
                    market_sessions=(
                        market_sessions if complete else min(market_sessions, horizon - 1)
                    ),
                    benchmark_entry=benchmark.get(calendar[plan.entry_index]),
                    benchmark_closes=benchmark,
                    cash_dividends=cash,
                    corporate_action=action or _discontinuous(entry, window),
                    now=now,
                )
                if outcome is None:
                    stats.unmeasured += 1
                    continue
                measured.append(outcome)
            written.extend(measured)
            # Set with the record's first outcome, so it always equals ``entry_close``.
            if record.reference_close is None and measured:
                references.append((record.id, measured[0].entry_close))
        if written:
            await repo.upsert_advice_outcomes(written)
            stats.outcomes += len(written)
            stats.final += sum(1 for outcome in written if outcome.final)
        for advice_id, close in references:
            await repo.set_advice_reference_close(advice_id, close)
            stats.reference_closes += 1

    @staticmethod
    def _complete(
        rows: dict[date, DayPrice],
        calendar: list[date],
        entry_index: int,
        horizon: int,
        last_day: date,
        benchmark: dict[date, float],
    ) -> bool:
        """Whether the ``horizon`` outcome may be final: the stock has a row on the
        horizon-th market session after entry and the index has a close on the last measured
        day, or ``FINAL_GRACE_SESSIONS`` more sessions have passed (suspended stock, missing
        index close: finalise with what there is)."""
        market_sessions = len(calendar) - 1 - entry_index
        if market_sessions < horizon:
            return False
        if market_sessions >= horizon + FINAL_GRACE_SESSIONS:
            return True
        return calendar[entry_index + horizon] in rows and last_day in benchmark

    async def _load_prices(
        self, symbols: list[str], dates: list[date], *, etf_sessions: int
    ) -> dict[str, dict[date, DayPrice]]:
        """Rows of the given symbols on the given sessions: stocks from the whole-market
        daily table, ETFs from their own table (``etf_sessions`` sessions up to the last
        date). One read per kind for the whole chunk."""
        repo = self.repository
        stocks = [s for s in symbols if not is_etf_symbol(s)]
        etfs = [s for s in symbols if is_etf_symbol(s)]
        raw: list[Any] = []
        if stocks:
            raw += await repo.list_market_stock_rows(stocks, dates)
        if etfs:
            raw += await repo.list_etf_rows(etfs, as_of=dates[-1], sessions=etf_sessions)
        inside = set(dates)
        prices: dict[str, dict[date, DayPrice]] = {}
        for row in sorted(raw, key=lambda r: (r.trading_date, r.source)):
            price = _usable(row)
            if price is not None and row.trading_date in inside:
                prices.setdefault(row.symbol.upper(), {})[row.trading_date] = price
        return prices

    @staticmethod
    def _entry_price(
        rows: dict[date, DayPrice], calendar: list[date], entry_index: int
    ) -> DayPrice | None:
        """The stock's row on the entry session, else its latest row within the previous
        ``ENTRY_LOOKBACK_SESSIONS`` sessions (it was suspended that day)."""
        for index in range(entry_index, max(-1, entry_index - ENTRY_LOOKBACK_SESSIONS - 1), -1):
            if calendar[index] in rows:
                return rows[calendar[index]]
        return None

    @staticmethod
    def _dividends(events: list[DividendEvent], entry: date, last: date) -> tuple[float, bool]:
        """Cash dividends per share and whether a stock dividend or a cash capital increase
        went ex after ``entry`` and up to ``last``. Events of one symbol and day count once
        (the largest cash figure), since the exchange lists a day under one kind."""
        cash_by_day: dict[date, float] = {}
        action = False
        for event in events:
            if not entry < event.ex_date <= last:
                continue
            cash_by_day[event.ex_date] = max(
                cash_by_day.get(event.ex_date, 0.0), event.cash_dividend_per_share or 0.0
            )
            if (event.stock_dividend_per_share or 0) > 0 or (
                event.cash_capital_increase_ratio or 0
            ) > 0:
                action = True
        return sum(cash_by_day.values()), action
