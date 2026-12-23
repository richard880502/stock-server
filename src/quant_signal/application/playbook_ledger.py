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

A week's last session that is not a Friday is only known to be a review day once a later week
has data; the trades are then judged for that review before the next session.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from uuid import uuid4

import numpy as np

from quant_signal.application.playbook import (
    _INDEX_NAMES,
    RECORD_MIN_CLOSED,
    RECORD_MIN_ENTRY_WEEKS,
    PlaybookService,
    _Context,
    _Reader,
    entry_review_days,
    review_days,
)
from quant_signal.application.playbook_ports import UNFINISHED_STATES
from quant_signal.application.ports import QuantRepository
from quant_signal.application.screener import snapshot_value
from quant_signal.domain.playbook import (
    Book,
    MaBreakExit,
    Odds,
    PlaybookDay,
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
    review_close,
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


def marker_id(rulebook_id: str) -> str:
    """The ``playbook_days`` id of a rulebook's ledger markers (``~`` is not allowed in ids)."""
    return f"~{rulebook_id}"[:64]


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
    reviews: dict[date, set[date]] = field(default_factory=dict)

    def index_of(self, day: date) -> int:
        """Place of the last session up to ``day``; -1 before the calendar."""
        return bisect_right(self.calendar, day) - 1

    def reviews_known(self, day: date) -> set[date]:
        """The review days as they could be told after the close of ``day``."""
        if day not in self.reviews:
            self.reviews[day] = set(review_days(self.calendar[: self.index_of(day) + 1]))
        return self.reviews[day]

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
        if day in self.reviews_known(day):
            ranks = await self.reader.ranks(rulebook, setup, day)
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
            previous = trade.last_day
            if (
                previous is not None
                and previous.weekday() < 4
                and previous not in self.reviews_known(previous)
                and previous in self.reviews_known(day)
            ):
                seen = await self.session(trade, rulebook, previous)
                # The review of ``previous`` is known now: judge it before today's close.
                ranks = await self.reader.ranks(
                    rulebook, _setup(rulebook, trade.setup), previous
                )
                if ranks is not None:
                    seen = replace(seen, is_review_day=True, rank=ranks.get(trade.symbol))
                    trade = review_close(trade, seen, rulebook, ignore_market=ignore_market)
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
        contexts: dict[date, _Context] = {}

        async def context_of(day: date) -> _Context:
            if day not in contexts:
                contexts[day] = await self.service._context(market.reader, rulebook, day)
            return contexts[day]

        async def mark(day: date, review: bool) -> None:
            payload = {}
            if review:
                context = await context_of(day)
                payload["universe"] = sorted(
                    symbol
                    for symbol, row in context.rows.items()
                    if (snapshot_value(row, "avg_turnover_20d") or 0) >= rulebook.min_turnover
                )
            await repo.save_playbook_day(
                PlaybookDay(
                    rulebook_id=marker,
                    version=rulebook.version,
                    trading_date=day,
                    review_date=day if review else None,
                    data_complete=True,
                    payload=payload,
                    created_at=now,
                )
            )

        for day in market.calendar[: market.index_of(until) + 1]:
            if day < start or (last is not None and day <= last.trading_date):
                continue
            known = market.reviews_known(day)
            place = market.index_of(day)
            # The newest session is left for a later round while its list (on a review day)
            # or index close is still missing, even when the day was published without it.
            if day == market.calendar[-1] and (
                (day in known and await market.reader.snapshot_day(day) != day)
                or await market.exposure(rulebook, day, exact=True) is None
            ):
                break
            # Review days that can first be told today: today, or a week that ended early.
            fresh = {day} & known
            if place and market.calendar[place - 1].weekday() < 4:
                before = market.calendar[place - 1]
                if before >= start and before in known:
                    fresh.add(before)
                    await mark(before, True)
            entry = entry_review_days(rulebook, sorted(known))
            window = [
                review
                for review in entry
                if review >= start
                and place - market.index_of(review) < rulebook.entry.valid_sessions
            ]
            await self._open_session(
                market, rulebook, day, until, window, fresh & set(entry), context_of, stats
            )
            await mark(day, day in known)
            stats.sessions += 1

    async def _open_session(
        self,
        market: _Market,
        rulebook: Rulebook,
        day: date,
        until: date,
        window: Sequence[date],
        fresh: set[date],
        context_of,
        stats: LedgerStats,
    ) -> None:
        if not window:
            return
        hash_ = rules.spec_hash(rulebook)
        history = await self.repository.latest_playbook_stats(rulebook.id, rulebook.version, hash_)
        books: list[Book] = ["shadow"] if rulebook.status == "shadow" else ["live", "blocked"]
        for setup in rulebook.setups:
            found = None if history is None else history.setups.get(setup.key)
            enough = found is not None and found.evidence_grade == "enough"
            listed: dict[date, dict[str, int]] = {}
            for review in window:
                ranks = await market.reader.ranks(rulebook, setup, review)
                if ranks is None:
                    continue
                context = await context_of(review)
                listed[review] = {
                    symbol: rank
                    for symbol, rank in ranks.items()
                    if rank <= setup.top_n and not self._avoided(context, symbol)
                }
            for book in books:
                if book != "shadow" and not enough:
                    continue  # not "可進場" and not "kept out by the market only"
                candidates: dict[str, date] = {}
                for review in sorted(listed):
                    if book == "blocked":
                        exposure = await market.exposure(rulebook, review, exact=True)
                        if review not in fresh or exposure is None or exposure > 0:
                            continue
                    for symbol in listed[review]:
                        # The newest list before today wins; else today's own.
                        if review < day or symbol not in candidates:
                            candidates[symbol] = review
                if book != "blocked":
                    if not await market.exposure(rulebook, day, exact=True):
                        continue
                for symbol, review in sorted(candidates.items()):
                    promised = None
                    if found is not None:
                        odds = found.market_ignored if book == "blocked" else found.normal
                        promised = None if odds is None else odds.model_dump(mode="json")
                    stats.opened += await self._add(
                        market,
                        rulebook,
                        setup,
                        symbol,
                        review,
                        day,
                        until,
                        review in fresh,
                        book,
                        await context_of(review),
                        listed[review][symbol],
                        promised,
                    )

    @staticmethod
    def _avoided(context: _Context, symbol: str) -> bool:
        row = context.rows.get(symbol)
        return row is not None and any(
            rules.avoid_holds(rule, flags=row.flags, crowded_weak=context.crowded.get(symbol))
            for rule in context.rulebook.avoid
        )

    async def _add(
        self,
        market: _Market,
        rulebook: Rulebook,
        setup: RulebookSetup,
        symbol: str,
        review: date,
        day: date,
        until: date,
        fresh: bool,
        book: Book,
        context: _Context,
        rank: int,
        promised: dict | None,
    ) -> bool:
        """Record one trade of the list of ``review`` decided on ``day``, unless the stock had
        an unfinished one of this setup or (outside ``blocked``) the market had already allowed
        buying it on an earlier session, when it would have been recorded then or was not
        "可進場". ``fresh``: the review day could only be told today, so nothing was earlier."""
        stored, _ = await self.repository.list_playbook_trades(
            rulebook_id=rulebook.id,
            version=rulebook.version,
            setup=setup.key,
            book=book,
            symbol=symbol,
        )
        for trade in stored:
            last_day = date.fromisoformat(trade.progress["last_day"])
            unfinished = trade.state in UNFINISHED_STATES
            for moment in (review, day):
                if trade.review_date < moment and (unfinished or last_day > moment):
                    return False
            if trade.review_date == review:
                return False
        ignore_market = book == "blocked"
        trade = await market.carry(
            new_trade(setup.key, symbol, review),
            rulebook,
            day,
            ignore_market=ignore_market,
        )
        if not ignore_market and not (
            trade.signalled and (fresh or trade.signal_date == day)
        ):
            return False
        trade = await market.carry(trade, rulebook, until, ignore_market=ignore_market)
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
                "market_exposure": await market.exposure(rulebook, review, exact=True),
                "margin_usage_pct": context.margin_usage.get(symbol),
                "index": _INDEX_NAMES.get(rules.market_index(rulebook.market) or ""),
            },
            promised_odds=promised,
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
        for (rulebook_id, version, review), records in groups.items():
            marked = await self.repository.get_playbook_day(
                marker_id(rulebook_id), version, review
            )
            universe = [] if marked is None else marked.payload.get("universe", [])
            rulebook = Rulebook.model_validate(records[0].rulebook)
            first = market.index_of(review)
            last = max(market.index_of(record.exit_date) for record in records)
            days = market.calendar[max(first, 0) : last + 1]
            await market.load(universe, first - 1)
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
        everything, _ = await self.repository.list_playbook_trades(
            rulebook_id=rulebook_id, version=version, setup=setup, book=book
        )
        groups: dict[tuple[str, int, str, str], list[PlaybookTradeRecord]] = {}
        for trade in everything:
            key = (trade.rulebook_id, trade.version, trade.setup, trade.book)
            groups.setdefault(key, []).append(trade)
        summaries = [await self._summary(groups[key]) for key in sorted(groups)]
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

    async def _summary(self, trades: Sequence[PlaybookTradeRecord]) -> RecordSummary:
        first = trades[0]
        rulebook = Rulebook.model_validate(first.rulebook)
        closed = [t for t in trades if t.state == "closed" and t.net_return_pct is not None]
        open_ = [t for t in trades if t.state == "open" and t.net_return_pct is not None]
        wins = sum(t.net_return_pct > 0 for t in closed)
        weeks = len({(t.entry_date or t.review_date).isocalendar()[:2] for t in closed})
        enough = len(closed) >= RECORD_MIN_CLOSED and weeks >= RECORD_MIN_ENTRY_WEEKS

        stats = await self.repository.latest_playbook_stats(
            first.rulebook_id, first.version, rules.spec_hash(rulebook)
        )
        found = None if stats is None else stats.setups.get(first.setup)
        historical: Odds | None = None
        if found is not None:
            historical = found.market_ignored if first.book == "blocked" else found.normal
        live: Odds | None = None
        if enough:
            live = summarize(
                [trade_from_record(t) for t in closed], designed_on=rulebook.designed_on
            )

        text = warning = None
        if first.book == "blocked":
            bought = closed + open_
            if bought:
                mean = float(np.mean([t.net_return_pct for t in bought]))
                text = f"大盤叫你等的 {len(bought)} 檔，後來平均 {mean:+.1f}%。"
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
            rulebook_id=first.rulebook_id,
            version=first.version,
            setup=first.setup,
            setup_label=_label(rulebook, first.setup),
            book=first.book,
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
