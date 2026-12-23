"""The live record of the playbook: three books of trades and their summaries (spec section 8).

``PlaybookLedger.run`` follows ``PlaybookService.build_day``: it carries every unfinished trade
to the published day with ``advance_trade`` (the same function the history replay uses) and
opens the new ones. Books: ``live`` (stocks of the active rules that could be entered),
``blocked`` (listed while the market rule said no, bought anyway for comparison), ``shadow``
(rules on trial).

Nothing already recorded is computed again: a trade never re-reads a session it has seen, and
each rulebook keeps the sessions whose new trades were decided (marker rows in
``playbook_days`` under an id no rulebook can have), so later corrections of official data do
not rewrite history. Every step uses only what was known on its session, so catching up after
an outage gives what daily runs would have.

A ``live`` trade is recorded on the first day the site says 可進場 about the stock: the same
``_assess`` of the same day the screens use, once per list. When a week ends early without
notice, its list exists for the books, as for the screens, only from the next session on
(``review_known_on``).
"""

from __future__ import annotations

import asyncio
import logging
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import numpy as np

from quant_signal.application.playbook import (
    _INDEX_NAMES,
    RECORD_MIN_CLOSED,
    RECORD_MIN_ENTRY_WEEKS,
    PlaybookService,
    _assess,
    _Context,
    _Reader,
    liquid_symbols,
    marker_id,
    review_known_on,
)
from quant_signal.application.playbook_ports import UNFINISHED_STATES
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.playbook import (
    Book,
    MaBreakExit,
    Odds,
    PlaybookDay,
    PlaybookTrade,
    PlaybookTradeRecord,
    RecordResponse,
    RecordSummary,
    Rulebook,
    RulebookSetup,
    TradeState,
)
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.market_position import unbroken_tail
from quant_signal.quant.playbook_odds import summarize, with_baseline
from quant_signal.quant.playbook_replay import (
    Session,
    Trade,
    advance_trade,
    new_trade,
    record_fields,
    trade_from_record,
)
from quant_signal.quant.screener import daily_returns

logger = logging.getLogger(__name__)

# Closed live trades before a much worse record than history is flagged.
WARNING_MIN_CLOSED = 60
MAX_RECORD_LIMIT = 200
# Extra sessions of prices read before a moving-average window.
_LEVEL_MARGIN = 10

BLOCKED_NOTE = "大盤空手時沒有進場；這筆是照名單直接買的對照。"
UNFILLED_NOTE = "有效期內無法成交。"
VOID_NOTE = "單日變動超過漲跌停限制，價格不可比，這筆不計。"
WARNING_TEXT = "近期明顯低於歷史，請保守看待。"
_FEW_TEXT = "筆數太少還不算勝率"


@dataclass
class LedgerStats:
    opened: int = 0
    updated: int = 0
    sessions: int = 0  # sessions whose new trades were decided, over all rulebooks
    failed: int = 0  # trades that could not be carried on this round

    @property
    def changed(self) -> bool:
        return bool(self.opened or self.updated)


@dataclass
class _Market:
    """Stored prices, index states and ranks, read once per run."""

    repository: QuantRepository
    reader: _Reader
    calendar: list[date]
    prices: dict[str, dict[date, tuple[float, float]]] = field(default_factory=dict)
    read: dict[str, int] = field(default_factory=dict)  # symbol -> first calendar index read
    indexes: dict[str, tuple[list[date], list[float]]] = field(default_factory=dict)
    exposures: dict[tuple[str, str], np.ndarray] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Session -> the (newest) review day first known after its close.
        self.due: dict[date, date] = {}
        for review, known in review_known_on(self.calendar).items():
            self.due[known] = max(review, self.due.get(known, review))

    def index_of(self, day: date) -> int:
        """Place of the last session up to ``day``; -1 before the calendar."""
        return bisect_right(self.calendar, day) - 1

    async def load(self, symbols: Sequence[str], first: int) -> None:
        """Daily closes and changes of ``symbols`` from calendar place ``first`` on."""
        first = max(first, 0)
        wanted = [s for s in symbols if s not in self.read or self.read[s] > first]
        if not wanted:
            return
        for row in await self.repository.list_market_stock_rows(wanted, self.calendar[first:]):
            self.prices.setdefault(row.symbol, {})[row.trading_date] = (row.close, row.change)
        for symbol in wanted:
            self.read[symbol] = first

    def returns(self, symbol: str, days: Sequence[date]) -> np.ndarray:
        """``change / (close - change)`` per day; nan without a quote."""
        stored = self.prices.get(symbol, {})
        nan = (np.nan, np.nan)
        table = np.array(
            [stored.get(day, nan) for day in days],
            dtype=float,  # a missing change is nan too
        ).reshape(len(days), 2)
        return daily_returns(table[:, 0], table[:, 1])

    async def exposure(self, rulebook: Rulebook, day: date, *, exact: bool) -> float | None:
        """The market rule's share after ``day``; None when it cannot be told. Without
        ``exact`` a session with no index close keeps the last known state."""
        rule = rulebook.market
        index = rules.market_index(rule)
        if index is None:
            return float(rules.exposure_by_session(rule, [1.0])[-1])
        if index not in self.indexes:
            history = unbroken_tail(
                [
                    (row.trading_date, row.close)
                    for row in await self.repository.list_index_closes(
                        index, end=self.calendar[-1]
                    )
                ]
            )
            self.indexes[index] = ([d for d, _ in history], [c for _, c in history])
        days, closes = self.indexes[index]
        place = bisect_right(days, day) - 1
        if place < 0 or place + 1 < rules.min_history(rule) or (exact and days[place] != day):
            return None
        key = (index, rule.model_dump_json())
        if key not in self.exposures:
            self.exposures[key] = rules.exposure_by_session(rule, closes)
        return float(self.exposures[key][place])

    async def session(self, trade: Trade, rulebook: Rulebook, day: date) -> Session:
        setup = _setup(rulebook, trade.setup)
        ranks = None
        if (due := self.due.get(day)) is not None:
            ranks = await self.reader.ranks(rulebook, setup, due)
        place = self.index_of(day)
        close = self.prices.get(trade.symbol, {}).get(day, (None, None))[0]
        levels: Sequence[float] | np.ndarray = ()
        windows = [rule.window for rule in rulebook.exits if isinstance(rule, MaBreakExit)]
        if windows:
            days = self.calendar[max(place - max(windows) - _LEVEL_MARGIN, 0) : place + 1]
            returns = self.returns(trade.symbol, days)
            quoted = np.flatnonzero(np.isfinite(returns))
            if quoted.size:
                levels = np.cumprod(1.0 + np.nan_to_num(returns[quoted[0] :]))
        exposure = await self.exposure(rulebook, day, exact=False)
        return Session(
            day=day,
            ret=float(self.returns(trade.symbol, [day])[0]),
            exposure=1.0 if exposure is None else exposure,
            is_review_day=ranks is not None,
            rank=None if ranks is None else ranks.get(trade.symbol),
            close=close,
            levels=levels,
        )

    async def carry(
        self, trade: Trade, rulebook: Rulebook, until: date, *, ignore_market: bool
    ) -> Trade:
        """The trade after every session it has not seen, up to ``until``."""
        if trade.finished:
            return trade
        start = trade.last_day or trade.review_date
        windows = [rule.window for rule in rulebook.exits if isinstance(rule, MaBreakExit)]
        first = self.index_of(start) - (max(windows) + _LEVEL_MARGIN if windows else 1)
        await self.load([trade.symbol], first)
        for day in self.calendar[self.index_of(start) : self.index_of(until) + 1]:
            if day < trade.review_date or (trade.last_day is not None and day <= trade.last_day):
                continue
            session = await self.session(trade, rulebook, day)
            trade = advance_trade(trade, session, rulebook, ignore_market=ignore_market)
            if trade.finished:
                break
        return trade


def _setup(rulebook: Rulebook, key: str) -> RulebookSetup:
    return next(setup for setup in rulebook.setups if setup.key == key)


def _note(trade: Trade, book: Book) -> str | None:
    if trade.state == "void":
        return VOID_NOTE
    if trade.state == "unfilled":
        return UNFILLED_NOTE
    return BLOCKED_NOTE if book == "blocked" else None


class PlaybookLedger:
    def __init__(
        self, repository: QuantRepository, *, rulebooks: Sequence[Rulebook] | None = None
    ) -> None:
        self.repository = repository
        self.service = PlaybookService(repository, rulebooks=rulebooks)

    # ------------------------------------------------------------------ writing

    async def run(self, days: Sequence[PlaybookDay], *, now: datetime | None = None) -> LedgerStats:
        """Bring the books up to the days ``build_day`` returned. Running again, or after an
        outage, gives the same rows."""
        stats = LedgerStats()
        if not days:
            return stats
        now = now or datetime.now(UTC)
        reader = _Reader(self.repository)
        target = max(day.trading_date for day in days)
        market = _Market(self.repository, reader, await reader.calendar(target))
        if not market.calendar:
            return stats

        await self._advance(market, target, stats)
        published = {(day.rulebook_id, day.version): day.trading_date for day in days}
        for rulebook in self.service.rulebooks:
            until = published.get((rulebook.id, rulebook.version))
            if until is not None and rulebook.status != "retired":
                await self._open(market, rulebook, until, now, stats)
        await self._compare(market)
        return stats

    async def _advance(self, market: _Market, target: date, stats: LedgerStats) -> None:
        """Every unfinished trade of every version, under the rules stored on it."""
        records = await self.repository.list_unfinished_playbook_trades()
        if not records:
            return
        oldest = min(market.index_of(record.review_date) for record in records)
        await market.load(sorted({record.symbol for record in records}), oldest - 1)
        for record in records:
            try:
                rulebook = Rulebook.model_validate(record.rulebook)
                trade = await market.carry(
                    trade_from_record(record),
                    rulebook,
                    target,
                    ignore_market=record.book == "blocked",
                )
                stats.updated += await self._write(record, trade)
            except Exception:
                stats.failed += 1
                logger.exception("playbook trade %s could not be carried on", record.id)

    async def _write(self, record: PlaybookTradeRecord, trade: Trade) -> bool:
        fields = record_fields(trade)
        fields["note"] = _note(trade, record.book)
        changed = record.model_copy(update=fields)
        if changed == record:
            return False
        return await self.repository.update_playbook_trade(changed)

    async def _open(
        self,
        market: _Market,
        rulebook: Rulebook,
        until: date,
        now: datetime,
        stats: LedgerStats,
    ) -> None:
        """Decide the new trades of each session not yet decided for this rulebook."""
        repo = self.repository
        start = await repo.first_playbook_day(rulebook.id, rulebook.version)
        if start is None:
            return
        marker = marker_id(rulebook.id)
        last = await repo.latest_playbook_day(marker, rulebook.version)
        for day in market.calendar[: market.index_of(until) + 1]:
            if day < start or (last is not None and day <= last.trading_date):
                continue
            review = market.due.get(day)
            # The newest session is left for a later round while its list (when one is due)
            # or index close is still missing, even when the day was published without it.
            if day == market.calendar[-1] and (
                (review is not None and await market.reader.snapshot_day(review) != review)
                or await market.exposure(rulebook, day, exact=True) is None
            ):
                break
            context = await self.service._context(market.reader, rulebook, day)
            await self._open_session(market, context, start, until, stats)
            if review is not None and review != day and review >= start:
                await self._mark(market, rulebook, review, review, now)
            await self._mark(market, rulebook, day, day if review == day else None, now)
            stats.sessions += 1

    async def _mark(
        self, market: _Market, rulebook: Rulebook, day: date, review: date | None, now: datetime
    ) -> None:
        """``day`` is decided. A review day also keeps what its snapshot is needed for later:
        the stocks the baseline buys, and the ranks a holding is judged by."""
        payload: dict[str, Any] = {}
        if review is not None:
            rows = await market.reader.snapshot(review)
            payload["universe"] = liquid_symbols(rulebook, rows)
            if rows:
                payload["ranks"] = {}
                for setup in rulebook.setups:
                    ranks = await market.reader.ranks(rulebook, setup, review)
                    if ranks is None:
                        continue  # not rankable, which is not the same as nobody ranked
                    payload["ranks"][setup.key] = {
                        symbol: rank
                        for symbol, rank in ranks.items()
                        if rank <= setup.keep_top
                    }
        await self.repository.save_playbook_day(
            PlaybookDay(
                rulebook_id=marker_id(rulebook.id),
                version=rulebook.version,
                trading_date=day,
                review_date=review,
                data_complete=True,
                payload=payload,
                created_at=now,
            )
        )

    async def _open_session(
        self, market: _Market, context: _Context, start: date, until: date, stats: LedgerStats
    ) -> None:
        """The trades of one day: what the site says that day about the newest list. Lists
        from before ``start``, the first recorded day, are not ours to record."""
        review, rulebook = context.review_date, context.rulebook
        if review is None or review < start:
            return
        known = review_known_on(context.sessions)[review]
        exposure = context.market.exposure
        for setup in rulebook.setups:
            _, _, grade, _ = context.odds(setup.key)
            book: Book
            if rulebook.status == "shadow":
                book, due = "shadow", context.entry_open
            elif grade != "enough":
                continue  # not 可進場, and not kept out by the market only
            elif context.entry_open:
                book, due = "live", True
            else:
                book = "blocked"
                due = known == context.as_of and exposure is not None and exposure <= 0
            if not due:
                continue
            for symbol, rank in context.ranks[setup.key].items():
                if rank > setup.top_n:
                    continue
                if _assess(context, symbol).status in ("avoid", "insufficient"):
                    continue
                stats.opened += await self._add(
                    market, context, setup, symbol, rank, known, until, book
                )

    async def _add(
        self,
        market: _Market,
        context: _Context,
        setup: RulebookSetup,
        symbol: str,
        rank: int,
        known: date,
        until: date,
        book: Book,
    ) -> bool:
        """Record one trade of the current list, signalled today, unless this list already
        gave one or the stock still had an unfinished one of this setup when it came out."""
        rulebook, review, day = context.rulebook, context.review_date, context.as_of
        stored, _ = await self.repository.list_playbook_trades(
            rulebook_id=rulebook.id,
            version=rulebook.version,
            setup=setup.key,
            book=book,
            symbol=symbol,
        )
        for trade in stored:
            last_day = date.fromisoformat(trade.progress["last_day"])
            if (
                trade.review_date == review
                or trade.state in UNFINISHED_STATES
                or last_day > known
            ):
                return False
        ignore_market = book == "blocked"
        started = new_trade(setup.key, symbol, review)
        if day != review:
            started = new_trade(
                setup.key,
                symbol,
                review,
                last_day=market.calendar[market.index_of(day) - 1],
                waited=context.sessions_elapsed - 2,
            )
        trade = await market.carry(started, rulebook, until, ignore_market=ignore_market)
        odds = context.stats.setups.get(setup.key) if context.stats else None
        promised = None
        if odds is not None:
            promised = odds.market_ignored if ignore_market else odds.normal
        row = context.rows[symbol]
        record = PlaybookTradeRecord(
            id=uuid4(),
            rulebook_id=rulebook.id,
            version=rulebook.version,
            name=row.name,
            book=book,
            rulebook=rulebook.model_dump(mode="json"),
            evidence={
                "rank": rank,
                "close": row.close,
                "flags": list(row.flags),
                "market_exposure": context.market.exposure,
                "margin_usage_pct": context.margin_usage.get(symbol),
                "index": _INDEX_NAMES.get(rules.market_index(rulebook.market) or ""),
            },
            promised_odds=None if promised is None else promised.model_dump(mode="json"),
            note=_note(trade, book),
            setup=setup.key,
            symbol=symbol,
            review_date=review,
            **record_fields(trade),
        )
        return await self.repository.add_playbook_trade(record)

    async def _compare(self, market: _Market) -> None:
        """What buying every liquid stock, and the index, did over each closed trade."""
        closed, _ = await self.repository.list_playbook_trades(state="closed")
        waiting = [t for t in closed if t.baseline_pct is None or t.index_return_pct is None]
        if not waiting:
            return
        groups: dict[tuple[str, int, date], list[PlaybookTradeRecord]] = {}
        for record in waiting:
            key = (record.rulebook_id, record.version, record.review_date)
            groups.setdefault(key, []).append(record)
        universes: dict[tuple[str, int, date], list[str]] = {}
        for key in groups:
            rulebook_id, version, review = key
            marked = await self.repository.get_playbook_day(
                marker_id(rulebook_id), version, review
            )
            universes[key] = [] if marked is None else marked.payload.get("universe", [])
        # One read for all of them: the lists overlap a lot.
        oldest = min(market.index_of(review) for _, _, review in groups)
        await market.load(sorted(set().union(*universes.values())), oldest - 1)
        for key, records in groups.items():
            review, universe = key[2], universes[key]
            await asyncio.sleep(0)  # the prices of the live matcher share this loop
            rulebook = Rulebook.model_validate(records[0].rulebook)
            first = market.index_of(review)
            last = max(market.index_of(record.exit_date) for record in records)
            days = market.calendar[max(first, 0) : last + 1]
            baseline = with_baseline(
                [trade_from_record(record) for record in records],
                days,
                {symbol: market.returns(symbol, days) for symbol in universe},
                {review: universe},
                rulebook.cost,
            )
            for record, trade in zip(records, baseline, strict=True):
                changed = record.model_copy(
                    update={
                        "baseline_pct": trade.baseline_pct,
                        "index_return_pct": await self._index_return(rulebook, record),
                    }
                )
                if changed != record:
                    await self.repository.update_playbook_trade(changed)

    async def _index_return(
        self, rulebook: Rulebook, record: PlaybookTradeRecord
    ) -> float | None:
        index = rules.market_index(rulebook.market) or "TW"
        closes = {
            row.trading_date: row.close
            for row in await self.repository.list_index_closes(index, end=record.exit_date)
        }
        entry, leave = closes.get(record.entry_date), closes.get(record.exit_date)
        if not entry or leave is None:
            return None
        return round((leave / entry - 1) * 100, 4)

    # ------------------------------------------------------------------ reading

    async def record(
        self,
        *,
        rulebook_id: str | None = None,
        version: int | None = None,
        setup: str | None = None,
        state: TradeState | None = None,
        book: Book | None = None,
        symbol: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> RecordResponse:
        """The public record. ``state`` and ``symbol`` narrow the listed trades only, never
        the summaries."""
        everything = await self.repository.list_playbook_results(
            rulebook_id=rulebook_id, version=version, setup=setup, book=book
        )
        # Which blocked trades were bought after all, when the market turned in time.
        live = everything
        if book == "blocked":
            live = await self.repository.list_playbook_results(
                rulebook_id=rulebook_id, version=version, setup=setup, book="live"
            )
        bought = {_list_key(trade) for trade in live if trade.book == "live"}
        groups: dict[tuple[str, int, str, Book], list[PlaybookTrade]] = {}
        for trade in everything:
            key = (trade.rulebook_id, trade.version, trade.setup, trade.book)
            groups.setdefault(key, []).append(trade)
        summaries = [await self._summary(key, groups[key], bought) for key in sorted(groups)]
        trades, total = await self.repository.list_playbook_trades(
            rulebook_id=rulebook_id,
            version=version,
            setup=setup,
            state=state,
            book=book,
            symbol=symbol,
            limit=max(min(limit, MAX_RECORD_LIMIT), 0),
            offset=max(offset, 0),
        )
        return RecordResponse(
            summaries=summaries, trades=[trade.public() for trade in trades], total=total
        )

    async def _summary(
        self,
        key: tuple[str, int, str, Book],
        trades: Sequence[PlaybookTrade],
        bought: set[tuple],
    ) -> RecordSummary:
        rulebook_id, version, setup, book = key
        newest, _ = await self.repository.list_playbook_trades(
            rulebook_id=rulebook_id, version=version, setup=setup, book=book, limit=1
        )
        rulebook = Rulebook.model_validate(newest[0].rulebook)
        repeated = 0
        if book == "blocked":
            kept = [trade for trade in trades if _list_key(trade) not in bought]
            repeated, trades = len(trades) - len(kept), kept
        closed = [t for t in trades if t.state == "closed" and t.net_return_pct is not None]
        open_ = [t for t in trades if t.state == "open" and t.net_return_pct is not None]
        wins = sum(t.net_return_pct > 0 for t in closed)
        weeks = len({(t.entry_date or t.review_date).isocalendar()[:2] for t in closed})
        enough = len(closed) >= RECORD_MIN_CLOSED and weeks >= RECORD_MIN_ENTRY_WEEKS

        stats = await self.repository.latest_playbook_stats(
            rulebook_id, version, rules.spec_hash(rulebook)
        )
        found = None if stats is None else stats.setups.get(setup)
        historical: Odds | None = None
        if found is not None:
            historical = found.market_ignored if book == "blocked" else found.normal
        live: Odds | None = None
        if enough:
            live = summarize(
                [
                    trade_from_record(PlaybookTradeRecord(**t.model_dump(), rulebook={}))
                    for t in closed
                ],
                designed_on=rulebook.designed_on,
            )

        text = warning = None
        if book == "blocked":
            followed = closed + open_
            if followed:
                mean = float(np.mean([t.net_return_pct for t in followed]))
                text = f"大盤叫你等的 {len(followed)} 檔，後來平均 {mean:+.1f}%。"
            if repeated:
                text = (
                    f"{text or ''}另有 {repeated} 檔在名單有效期內等到大盤轉強，"
                    "記在正式紀錄，這裡不算。"
                )
        elif closed:
            counts = f"已結束 {len(closed)} 筆：{wins} 賺 {len(closed) - wins} 賠"
            if not enough:
                text = f"{counts}，{_FEW_TEXT}。"
            elif live is None or historical is None:
                text = f"{counts}。"
            else:
                text = _compare_text(live, historical)
        if (
            live is not None
            and historical is not None
            and len(closed) >= WARNING_MIN_CLOSED
            and live.expectancy_high < historical.expectancy_pct
        ):
            warning = WARNING_TEXT
        return RecordSummary(
            rulebook_id=rulebook_id,
            version=version,
            setup=setup,
            setup_label=_label(rulebook, setup),
            book=book,
            closed=len(closed),
            wins=wins,
            losses=len(closed) - wins,
            open=sum(t.state == "open" for t in trades),
            unfilled=sum(t.state == "unfilled" for t in trades),
            void=sum(t.state == "void" for t in trades),
            open_avg_pct=(
                round(float(np.mean([t.net_return_pct for t in open_])), 4) if open_ else None
            ),
            live_odds=live,
            historical_odds=historical,
            entry_weeks=weeks,
            comparison_text=text,
            warning_text=warning,
        )


def _list_key(trade: PlaybookTrade) -> tuple[str, int, str, str, date]:
    """One stock on one list of one rulebook, whatever the book."""
    return trade.rulebook_id, trade.version, trade.setup, trade.symbol, trade.review_date


def _label(rulebook: Rulebook, key: str) -> str:
    labels: Mapping[str, str] = {setup.key: setup.label for setup in rulebook.setups}
    return labels.get(key, key)


def _compare_text(live: Odds, historical: Odds) -> str:
    low, high = historical.win_rate_low, historical.win_rate_high
    if live.win_rate_pct < low:
        verdict = "低於歷史範圍"
    elif live.win_rate_pct > high:
        verdict = "高於歷史範圍"
    else:
        verdict = "正常範圍內"
    return f"實際 {live.win_rate_pct:.0f}%，歷史範圍 {low:.0f}–{high:.0f}%：{verdict}"
