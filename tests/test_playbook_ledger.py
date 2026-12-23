"""The live record: three books, catching up, frozen rules and thresholds (in memory).

The market is the service test's: the index rises (or falls) steadily, 1111 and 2222 make a
list of two, and the statistics grade is set by hand."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import numpy as np
from test_playbook_service import (
    FRIDAY,
    STOCKS,
    UNRANKED,
    A,
    B,
    C,
    D,
    World,
    at,
    book,
    stock_day,
    weekdays,
)

from quant_signal.application.playbook import (
    marker_id,
    rank_setup,
    review_days,
    review_known_on,
)
from quant_signal.application.playbook_ledger import PlaybookLedger
from quant_signal.application.screener import VERSION
from quant_signal.domain.playbook import PlaybookTradeRecord
from quant_signal.quant.playbook_replay import History
from quant_signal.quant.playbook_replay import replay as replay_all

# The first stored day is a Friday, so that week's list is the first one recorded.
START = date(2026, 11, 27)
END = date(2026, 12, 18)


async def world(**kwargs) -> World:
    stats = kwargs.pop("stats", "enough")
    return await World(**kwargs).fill(stats=stats)


async def run(w: World, day: date, rulebooks=None):
    """What the worker does on the evening of ``day``."""
    service = w.service
    if rulebooks is not None:
        service = type(w.service)(w.repo, rulebooks=rulebooks)
    days = await service.build_day(at(day), trading_date=day)
    return await PlaybookLedger(w.repo, rulebooks=service.rulebooks).run(days, now=at(day))


async def daily(w: World, start=START, end=END, **kwargs):
    for day in [d for d in w.sessions if start <= d <= end]:
        await run(w, day, **kwargs)


def rows(w: World) -> list[tuple]:
    """Every stored trade, without the random ids."""
    return sorted(
        (
            trade.model_dump(mode="json", exclude={"id"})
            for trade in w.repo.playbook_trades.values()
        ),
        key=lambda t: (t["review_date"], t["rulebook_id"], t["book"], t["symbol"]),
    )


def trades(w: World, **wanted) -> list[PlaybookTradeRecord]:
    return [
        t
        for t in w.repo.playbook_trades.values()
        if all(getattr(t, key) == value for key, value in wanted.items())
    ]


async def test_a_listed_stock_that_can_enter_goes_to_the_live_book():
    w = await world()
    await daily(w)
    assert {t.symbol for t in trades(w)} == {A, B}
    assert {t.book for t in trades(w)} == {"live"}
    first = min(trades(w, symbol=A), key=lambda t: t.review_date)
    assert (first.review_date, first.signal_date, first.entry_date) == (
        START,
        START,
        date(2026, 11, 30),
    )
    assert first.state == "open" and first.sessions == 14
    assert first.promised_odds["win_rate_pct"] == 47 and first.rulebook["id"] == w.book.id
    # One unfinished trade per stock: the later lists add nothing.
    assert len(trades(w)) == 2


async def test_running_the_same_day_twice_changes_nothing():
    w = await world()
    await daily(w)
    before = rows(w)
    days = dict(w.repo.playbook_days)
    assert not (await run(w, END)).changed
    assert rows(w) == before and w.repo.playbook_days.keys() == days.keys()


async def test_catching_up_after_an_outage_gives_what_daily_runs_give():
    one, other = await world(), await world()
    await daily(one)
    await daily(other, end=START + timedelta(days=4))
    await run(other, END)  # three weeks later
    assert rows(one) == rows(other)


async def test_a_week_ending_early_is_reviewed_once_the_next_one_starts():
    thursday, friday = date(2026, 12, 10), date(2026, 12, 11)
    one, other = [await world(holidays=(friday,)) for _ in range(2)]
    # From that Thursday on 1111 has lost its place, so its rank exit is due then.
    for w in (one, other):
        for day in [d for d in w.sessions if d >= thursday]:
            await w.set_snapshot(day, {A: {"score": 1}})
    await daily(one)
    await run(other, START)
    await run(other, END)
    assert rows(one) == rows(other)
    sold = min(trades(one, symbol=A), key=lambda t: t.review_date)
    assert (sold.state, sold.exit_reason, sold.exit_date) == (
        "closed",
        "rank_drop",
        date(2026, 12, 15),
    )
    # The list of that Thursday is recorded too, but it was only known on Monday evening:
    # nothing can be bought at Monday's close with it.
    newest = trades(one, symbol=C)[0]
    assert (newest.review_date, newest.signal_date) == (thursday, date(2026, 12, 14))
    assert newest.entry_date == date(2026, 12, 15)


async def test_before_a_scheduled_friday_holiday_the_list_is_out_on_thursday():
    thursday = date(2026, 12, 24)  # the exchange is closed on the 25th
    end = date(2026, 12, 28)
    w = await world(last=end, holidays=(date(2026, 12, 25),))
    await daily(w, start=thursday, end=end)
    assert {(t.review_date, t.signal_date, t.entry_date) for t in trades(w)} == {
        (thursday, thursday, end)
    }


async def test_statistics_arriving_mid_week_open_the_trade_the_site_shows():
    w = await world(stats=None)
    await daily(w, start=START, end=date(2026, 12, 1))
    assert trades(w) == []
    await w.set_stats("enough")
    wednesday = date(2026, 12, 2)
    verdict = await w.service.for_symbol(A, as_of=wednesday)
    assert verdict.status == "enter"
    await daily(w, start=wednesday, end=date(2026, 12, 3))
    trade = trades(w, symbol=A)[0]
    assert (trade.review_date, trade.signal_date, trade.entry_date) == (
        START,
        wednesday,
        date(2026, 12, 3),
    )


async def test_what_the_site_says_to_avoid_that_day_is_not_recorded():
    monday = date(2026, 11, 30)
    w = await world(stats=None)
    await run(w, START)
    await w.set_stats("enough")
    # Listed on Friday, under disposition from Monday on.
    for day in [d for d in w.sessions if monday <= d <= date(2026, 12, 3)]:
        await w.set_snapshot(day, {A: {"score": 85, "flags": ("disposition",)}})
    assert (await w.service.for_symbol(A, as_of=monday)).status == "avoid"
    await daily(w, start=monday, end=date(2026, 12, 3))
    assert {t.symbol for t in trades(w)} == {B}


async def test_the_record_and_the_history_replay_agree():
    """The same market through both callers of ``advance_trade``."""
    w = await world(holidays=(date(2026, 12, 11),))
    for day in [d for d in w.sessions if d >= date(2026, 12, 10)]:
        await w.set_snapshot(day, {A: {"score": 1}})
    await daily(w)
    sessions = [d for d in w.sessions if d <= END]
    setup = w.book.setups[0]
    reviews = [d for d in review_days(sessions) if d >= START]
    ranks = {}
    for day in reviews:
        found = await w.repo.list_market_factors(day, VERSION)
        ranks[day] = rank_setup(w.book, setup, found)
    returns = {symbol: np.zeros(len(sessions)) for symbol in STOCKS}
    history = History(
        sessions=sessions,
        returns=returns,
        exposure=np.ones(len(sessions)),
        ranks={setup.key: ranks},
        known_on=review_known_on(sessions),
    )
    names = ("symbol", "review_date", "state", "signal_date", "entry_date", "exit_date")
    played = {tuple(getattr(t, name) for name in names) for t in replay_all(w.book, history)}
    assert played == {tuple(getattr(t, name) for name in names) for t in trades(w)}
    assert len(played) > 2


async def test_a_review_day_keeps_its_ranks_after_the_snapshots_are_gone():
    w = await world()
    await daily(w)
    marked = await w.repo.get_playbook_day(marker_id(w.book.id), 1, START)
    assert marked.payload["ranks"] == {"surprise": {A: 1, B: 2, C: 3}}
    for day in [d for d in w.sessions if d < date(2026, 12, 18)]:
        await w.repo.replace_market_factors(day, VERSION, [])
    holding = await w.service.holding_status(A, date(2026, 11, 30), now=at(FRIDAY))
    assert holding.rule_bought and holding.status == "hold"


async def test_a_review_day_older_than_the_indicators_opens_and_sells_nothing():
    second = date(2026, 12, 4)
    for market_up in (True, False):
        w = await world(market_up=market_up)
        await w.set_snapshot(START, UNRANKED)
        rulebooks = [w.book, book(id="trial", status="shadow")]
        await daily(w, end=date(2026, 12, 3), rulebooks=rulebooks)
        assert trades(w) == []
        marked = await w.repo.get_playbook_day(marker_id(w.book.id), 1, START)
        assert marked.payload["ranks"] == {}

    # What was bought from an earlier list is kept through such a day.
    w = await world()
    await w.set_snapshot(second, UNRANKED)
    await daily(w, end=date(2026, 12, 10))
    assert {(t.symbol, t.review_date, t.state) for t in trades(w)} == {
        (A, START, "open"),
        (B, START, "open"),
    }


async def test_a_blocked_stock_bought_later_is_not_counted_twice():
    w = await world(market_up=False)
    await run(w, START)
    blocked = trades(w, symbol=A)[0]
    twin = blocked.model_copy(update={"id": uuid4(), "book": "live"})
    await w.repo.add_playbook_trade(twin)
    await run(w, END)
    ledger = PlaybookLedger(w.repo, rulebooks=[w.book])
    for wanted in (None, "blocked"):
        summary = next(
            s for s in (await ledger.record(book=wanted)).summaries if s.book == "blocked"
        )
        assert summary.open == 1
        assert "大盤叫你等的 1 檔" in summary.comparison_text
        assert "另有 1 檔" in summary.comparison_text


async def test_the_comparison_reads_the_prices_once():
    w = await world()
    # 1111 and 2222 lose their places on the 4th, their successors on the 11th: two lists
    # with closed trades are compared at once.
    out, later = {A: {"score": 1}, B: {"score": 2}}, {C: {"score": 1}, D: {"score": 2}}
    for day in [d for d in w.sessions if d >= date(2026, 12, 4)]:
        await w.set_snapshot(day, out if day < date(2026, 12, 11) else later)
    await run(w, START)
    reads = []
    real = w.repo.list_market_stock_rows

    async def counting(symbols, days):
        if len(days) > 1 and len(symbols) > 4:
            reads.append(days)
        return await real(symbols, days)

    w.repo.list_market_stock_rows = counting
    await PlaybookLedger(w.repo, rulebooks=[w.book]).run(
        await w.service.build_day(at(END), trading_date=END), now=at(END)
    )
    assert len({t.review_date for t in trades(w, state="closed")}) == 2
    assert all(t.baseline_pct is not None for t in trades(w, state="closed"))
    assert len(reads) == 1  # the whole universe, from the oldest list on


async def test_a_replaced_version_finishes_under_its_saved_rules():
    w = await world()
    await daily(w, end=date(2026, 12, 4))
    assert {t.state for t in trades(w)} == {"open"}
    newer = book(version=2, exits=[{"kind": "market_off"}])
    old = book(status="retired", exits=[{"kind": "market_off"}])
    for day in [d for d in w.sessions if date(2026, 12, 7) <= d <= END]:
        await w.set_snapshot(day, {A: {"score": 1}})
    w.book = newer
    await w.set_stats("enough")
    await daily(w, start=date(2026, 12, 7), rulebooks=[old, newer])
    finished = trades(w, version=1)
    # v1 still sells on the rank drop, which the newer files no longer have.
    assert [(t.state, t.exit_reason) for t in finished if t.symbol == A] == [
        ("closed", "rank_drop")
    ]
    assert {t.version for t in trades(w, state="open")} >= {2}
    closed = [t for t in finished if t.state == "closed"][0]
    assert closed.baseline_pct is not None and closed.index_return_pct > 0


async def test_later_corrections_do_not_rewrite_what_was_recorded():
    w = await world()
    await daily(w, end=date(2026, 12, 4))
    before = rows(w)
    # The list and the prices of past days are corrected afterwards.
    for day in [d for d in w.sessions if d <= date(2026, 12, 4)]:
        await w.set_snapshot(day, {C: {"score": 99}})
    await w.repo.upsert_market_stock_days(
        [stock_day(A, date(2026, 12, 1), close=105, change=5)]
    )
    assert not (await run(w, date(2026, 12, 4))).changed
    assert rows(w) == before


async def test_while_the_market_is_out_only_the_blocked_book_fills():
    w = await world(market_up=False)
    await daily(w)
    assert trades(w) and {t.book for t in trades(w)} == {"blocked"}
    assert all(t.entry_date and t.note for t in trades(w))
    record = await PlaybookLedger(w.repo, rulebooks=[w.book]).record()
    assert [(s.book, s.closed, s.open) for s in record.summaries] == [("blocked", 0, 2)]
    assert record.summaries[0].comparison_text.startswith("大盤叫你等的 2 檔")


async def test_without_enough_evidence_nothing_is_recorded():
    for stats in ("weak", None):
        w = await world(stats=stats)
        await daily(w)
        assert trades(w) == []
    w = await world(market_up=False, stats="poor")
    await daily(w)
    assert trades(w) == []
    assert await w.repo.latest_playbook_day(marker_id(w.book.id), 1) is not None


async def test_the_market_turning_on_within_the_window_opens_the_live_trade_then():
    monday = date(2026, 11, 30)
    w = await world()
    # Hold the rule out through the first review day: the index only recovers afterwards.
    calendar = w.sessions
    closes = {day: 20000 - 10 * i for i, day in enumerate(calendar)}
    closes.update({day: 30000 for day in calendar if day >= START - timedelta(days=1)})
    await w.set_index(True)
    for key, row in list(w.repo.index_closes.items()):
        w.repo.index_closes[key] = row.model_copy(update={"close": closes[key[1]]})
    await daily(w)
    live = min(trades(w, symbol=A, book="live"), key=lambda t: t.review_date)
    assert live.review_date == START and live.signal_date == monday
    assert [t.symbol for t in trades(w, book="blocked", review_date=START)] != []


async def test_a_shadow_rulebook_only_writes_the_shadow_book():
    shadow = book(id="trial", status="shadow")
    w = await world(stats=None)
    await daily(w, rulebooks=[w.book, shadow])
    assert trades(w) and {(t.rulebook_id, t.book) for t in trades(w)} == {("trial", "shadow")}
    record = await PlaybookLedger(w.repo, rulebooks=[w.book, shadow]).record(book="live")
    assert record.summaries == [] and record.total == 0


def finished(w: World, template: PlaybookTradeRecord, count: int, weeks: int, wins: int):
    mondays = weekdays(date(2026, 1, 5), date(2026, 12, 31))[::5][:weeks]
    for index in range(count):
        day = mondays[index % weeks]
        trade = template.model_copy(
            update={
                "id": uuid4(),
                "symbol": f"{9000 + index}.TW",
                "book": "live",
                "state": "closed",
                "entry_date": day,
                "exit_date": day + timedelta(days=30),
                "net_return_pct": 5.0 if index < wins else -5.0,
            }
        )
        w.repo.playbook_trades[trade.id] = trade


async def summary_of(count, weeks, wins):
    w = await world()
    await run(w, START)
    template = trades(w)[0]
    w.repo.playbook_trades.clear()
    finished(w, template, count, weeks, wins)
    record = await PlaybookLedger(w.repo, rulebooks=[w.book]).record(limit=5)
    assert record.total == count and len(record.trades) == min(count, 5)
    return record.summaries[0]


async def test_below_the_thresholds_there_are_counts_and_no_percentage():
    for count, weeks in ((29, 10), (40, 7)):
        summary = await summary_of(count, weeks, 12)
        assert summary.live_odds is None and summary.warning_text is None
        assert (summary.closed, summary.wins, summary.entry_weeks) == (count, 12, weeks)
        assert "%" not in summary.comparison_text and "還不算勝率" in summary.comparison_text


async def test_past_the_thresholds_the_record_stands_next_to_history():
    summary = await summary_of(40, 10, 18)
    assert summary.live_odds.win_rate_pct == 45 and summary.historical_odds.win_rate_pct == 47
    assert summary.comparison_text == "實際 45%，歷史範圍 43–51%：正常範圍內"
    assert summary.warning_text is None


async def test_a_record_clearly_below_history_is_flagged_only_from_sixty_trades():
    assert (await summary_of(59, 10, 10)).warning_text is None
    summary = await summary_of(60, 10, 10)
    assert "明顯低於歷史" in summary.warning_text
    assert "低於歷史範圍" in summary.comparison_text


async def test_the_stored_day_counts_only_the_live_book():
    w = await world(market_up=False)
    await daily(w)
    assert (await w.service.build_day(at(FRIDAY), trading_date=FRIDAY))[0].payload[
        "record_line"
    ]["open"] == 0
    assert set(STOCKS) >= {t.symbol for t in trades(w)}


async def test_the_newest_session_waits_for_its_index_close():
    w = await world()
    w.repo.index_closes.pop(("TW", START))
    await run(w, START)
    assert trades(w) == []
    assert await w.repo.latest_playbook_day(marker_id(w.book.id), 1) is None
    await w.set_index(True)
    w.sessions = [d for d in w.sessions if d <= START]
    await run(w, START)
    assert {t.symbol for t in trades(w)} == {A, B}


async def test_the_baseline_leaves_out_the_same_stocks_as_the_history():
    w = await world()
    await w.set_snapshot(
        START,
        {C: {"flags": ["disposition"]}, D: {"metrics": {"avg_turnover_20d": 1e6}}},
    )
    await run(w, START)
    marked = await w.repo.get_playbook_day(marker_id(w.book.id), 1, START)
    assert marked.payload["universe"] == sorted(set(STOCKS) - {C, D})
