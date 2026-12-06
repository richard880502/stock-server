"""Daily holdings review: service over the in-memory repository, point-in-time reads."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from paper_support import Clock, at, new_user, stock_row

from quant_signal.application.paper_jobs import ledger_entries
from quant_signal.application.paper_review import (
    PaperReviewService,
    benchmark_for,
    by_date,
    opened_holdings,
)
from quant_signal.application.paper_trading import PaperInvalid, PaperNotFound, PaperService
from quant_signal.domain.models import Bar, RiskFlag
from quant_signal.domain.paper import AccountCreate, PaperFillRecord, PaperOrderRecord
from quant_signal.domain.paper_actions import CorporateActionRecord
from quant_signal.domain.paper_proposals import ProposalRecord
from quant_signal.domain.short_data import DividendEvent
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant.engine import QuantSignalEngine
from quant_signal.quant.paper_calendar import is_trading_day, previous_trading_day

SYMBOL = "1101.TW"
LAST = date(2026, 12, 1)  # newest stored session
BUY_DAY = date(2026, 11, 25)


def _sessions(last: date, count: int) -> list[date]:
    days, current = [], last
    while len(days) < count:
        if is_trading_day(current):
            days.append(current)
        current -= timedelta(days=1)
    return sorted(days)


def _row(day: date, close: float, total_net: int | None):
    row = stock_row(SYMBOL, day, close=close, name="台泥")
    return row.model_copy(update={"total_net": total_net})


async def _repo(close: float = 100.0, flow=lambda day: 0) -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    await repo.upsert_market_stock_days(
        [_row(day, close, flow(day)) for day in _sessions(LAST, 30)]
    )
    return repo


async def _account(repo, *, cash: int = 1_000_000, now: datetime | None = None):
    paper = PaperService(repo, clock=Clock(now or at(date(2026, 11, 20), 10)))
    user = new_user()
    summary = await paper.create_account(user, AccountCreate(name="主帳戶", initial_cash=cash))
    return user, summary.id


async def _buy(
    repo, account_id, *, lots: int, day: date = BUY_DAY, price: str = "100", symbol: str = SYMBOL
) -> PaperOrderRecord:
    when = at(day, 10)
    shares = lots * 1000
    order = PaperOrderRecord(
        account_id=account_id,
        symbol=symbol,
        name="台泥",
        side="buy",
        order_type="market",
        lots=lots,
        session_date=day,
        created_at=when,
        updated_at=when,
    )
    await repo.add_paper_order(order)
    amount = int(Decimal(price) * shares)
    fill = PaperFillRecord(
        order_id=order.id,
        account_id=account_id,
        symbol=symbol,
        side="buy",
        shares=shares,
        price=Decimal(price),
        amount=amount,
        commission=int(amount * Decimal("0.001425")),
        tax=0,
        filled_at=when,
        price_source="tick",
        price_time=when,
    )
    assert await repo.apply_paper_fill(fill, ledger_entries(fill, when), now=when)
    return order


async def _accept(repo, account_id, user, order, *, stop, target) -> None:
    """An accepted AI proposal linked to ``order``, carrying a stop and a target."""
    when = at(order.session_date, 9, 30)
    await repo.add_paper_proposal(
        ProposalRecord(
            user_id=user,
            account_id=account_id,
            symbol=order.symbol,
            name="台泥",
            as_of=order.session_date,
            created_at=when,
            expires_at=when + timedelta(hours=4),
            status="accepted",
            action="buy",
            side="buy",
            order_id=order.id,
            decided_at=when,
            payload={"stop_loss": stop, "take_profit": target},
        )
    )


def _service(repo, now: datetime | None = None) -> PaperReviewService:
    return PaperReviewService(repo, clock=Clock(now or at(LAST, 18)))


def _kinds(position) -> dict[str, str]:
    return {a.kind: a.severity for a in position.alerts}


async def test_no_holdings() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    review = await _service(repo).review(user, account)
    assert review.positions == [] and review.summary.positions == 0
    assert review.summary.text == "目前沒有持股。" and review.as_of == LAST


async def test_only_the_owner_can_review() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    with pytest.raises(PaperNotFound):
        await _service(repo).review(new_user(), account)
    with pytest.raises(PaperNotFound):
        await _service(repo).review(user, new_user())


async def test_manual_position_has_no_stop_and_a_plain_summary() -> None:
    repo = await _repo(close=105.0)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    review = await _service(repo).review(user, account)
    (position,) = review.positions
    assert position.close == 105.0 and position.close_date == LAST
    assert position.unrealized_pnl == 105_000 - 100_142 and position.opened_on == BUY_DAY
    assert position.stop_loss is None and position.stop_distance_pct is None
    assert _kinds(position) == {"no_stop": "info"}
    assert position.severity == "info"
    assert position.alerts[0].link == f"/stock/{SYMBOL}"
    assert review.summary.info == 1 and "沒有已觸及、接近或變化的項目" in review.summary.text
    assert any("法人說明會" in note for note in review.notes)


async def test_stop_and_target_levels_come_from_the_accepted_proposal() -> None:
    repo = await _repo(close=98.0)
    user, account = await _account(repo)
    order = await _buy(repo, account, lots=1)
    await _accept(repo, account, user, order, stop=97, target=120)
    (position,) = (await _service(repo).review(user, account)).positions
    assert (position.stop_loss, position.take_profit) == (97.0, 120.0)
    assert position.stop_distance_pct == -1.02 and position.target_distance_pct == 22.45
    assert _kinds(position)["stop_loss"] == "watch" and "no_stop" not in _kinds(position)


async def test_stop_crossed_and_target_reached() -> None:
    repo = await _repo(close=94.0)
    user, account = await _account(repo)
    order = await _buy(repo, account, lots=1)
    await _accept(repo, account, user, order, stop=95, target=None)
    review = await _service(repo).review(user, account)
    assert _kinds(review.positions[0])["stop_loss"] == "action"
    assert review.summary.action == 1 and "1 檔有項目已觸及" in review.summary.text

    repo = await _repo(close=112.0)
    user, account = await _account(repo)
    order = await _buy(repo, account, lots=1)
    await _accept(repo, account, user, order, stop=95, target=110)
    assert _kinds((await _service(repo).review(user, account)).positions[0])["take_profit"] == (
        "action"
    )


async def test_a_proposal_of_an_earlier_holding_does_not_apply() -> None:
    repo = await _repo(close=100.0)
    user, account = await _account(repo)
    first = await _buy(repo, account, lots=1, day=date(2026, 11, 20))
    await _accept(repo, account, user, first, stop=95, target=110)
    # sell everything, then buy again by hand
    sold = at(date(2026, 11, 23), 10)
    sell_order = first.model_copy(update={"id": __import__("uuid").uuid4(), "side": "sell"})
    await repo.add_paper_order(sell_order)
    fill = PaperFillRecord(
        order_id=sell_order.id,
        account_id=account,
        symbol=SYMBOL,
        side="sell",
        shares=1000,
        price=Decimal("100"),
        amount=100_000,
        commission=142,
        tax=300,
        filled_at=sold,
        price_source="tick",
        price_time=sold,
    )
    assert await repo.apply_paper_fill(fill, ledger_entries(fill, sold), now=sold)
    await _buy(repo, account, lots=1, day=BUY_DAY)
    (position,) = (await _service(repo).review(user, account)).positions
    assert position.opened_on == BUY_DAY and position.stop_loss is None
    assert _kinds(position) == {"no_stop": "info"}


async def test_flow_reversal_needs_buying_at_the_open_then_selling() -> None:
    def flow(day: date) -> int:
        # 5 sessions before the buy day: +1.5M in all; from the buy day on: -2M a session.
        return 300_000 if day < BUY_DAY else -2_000_000

    repo = await _repo(flow=flow)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    (position,) = (await _service(repo).review(user, account)).positions
    assert _kinds(position)["flow_reversal"] == "watch"

    repo = await _repo(flow=lambda day: -2_000_000)  # was never being bought
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    assert "flow_reversal" not in _kinds((await _service(repo).review(user, account)).positions[0])


async def test_flow_with_a_missing_day_gives_no_alert() -> None:
    repo = await _repo(flow=lambda day: None if day == LAST else -1)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    assert "flow_reversal" not in _kinds((await _service(repo).review(user, account)).positions[0])


async def test_upcoming_ex_dividend_inside_the_window_only() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=2)
    available = datetime(2026, 11, 1, tzinfo=UTC)

    def event(ex: date, symbol: str = SYMBOL) -> DividendEvent:
        return DividendEvent(
            symbol=symbol,
            ex_date=ex,
            kind="ex_dividend",
            source="test",
            cash_dividend_per_share=1.5,
            available_at=available,
        )

    # LAST is Tue 12/1: 12/2 is 1 session away, 12/15 is 10 sessions away, 12/16 is 11.
    await repo.upsert_dividend_events(
        [event(date(2026, 12, 2)), event(date(2026, 12, 16), "2330.TW"), event(date(2026, 12, 15))]
    )
    (position,) = (await _service(repo).review(user, account)).positions
    ex = [a for a in position.alerts if a.kind == "ex_date"]
    assert [a.severity for a in ex] == ["watch", "info"]
    assert "NT$3,000" in ex[0].message and "1 個交易日後" in ex[0].message
    assert "10 個交易日後" in ex[1].message


async def test_ex_dividend_published_after_the_date_is_not_known_then() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    await repo.upsert_dividend_events(
        [
            DividendEvent(
                symbol=SYMBOL,
                ex_date=date(2026, 12, 2),
                kind="ex_dividend",
                source="test",
                cash_dividend_per_share=1.0,
                available_at=datetime(2026, 11, 30, 12, tzinfo=UTC),
            )
        ]
    )
    service = _service(repo)
    before = await service.review(user, account, date(2026, 11, 27))
    assert "ex_date" not in _kinds(before.positions[0])
    after = await service.review(user, account, LAST)
    assert "ex_date" in _kinds(after.positions[0])


async def test_risk_flags_disposition_outranks_attention() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    available = datetime(2026, 11, 1, tzinfo=UTC)
    flags = [
        RiskFlag(
            symbol=SYMBOL, kind=kind, start_date=date(2026, 11, 28), end_date=None,
            reason="測試", source="test", available_at=available,
        )
        for kind in ("attention", "disposition")
    ]  # fmt: skip
    await repo.upsert_risk_flags(flags)
    (position,) = (await _service(repo).review(user, account)).positions
    assert [a.severity for a in position.alerts if a.kind == "risk_flag"] == ["action"]


async def test_concentration_uses_equity_including_cash() -> None:
    repo = await _repo()
    user, account = await _account(repo, cash=1_000_000)
    await _buy(repo, account, lots=6)  # ~600k of ~1M equity
    (position,) = (await _service(repo).review(user, account)).positions
    assert 60 < position.weight_pct < 61
    assert _kinds(position)["concentration"] == "action"

    repo = await _repo()
    user, account = await _account(repo, cash=1_000_000)
    await _buy(repo, account, lots=3)
    assert _kinds((await _service(repo).review(user, account)).positions[0])["concentration"] == (
        "watch"
    )


def _bars(symbol: str, closes: list[float], last: date) -> list[Bar]:
    """One bar per trading day ending on ``last``; each is published at 06:00 UTC that day."""
    days = _sessions(last, len(closes))
    return [
        Bar(
            symbol=symbol,
            trading_date=day,
            open=close,
            high=close * 1.005,
            low=close * 0.995,
            close=close,
            adjusted_close=close,
            volume=1_000_000,
            available_at=datetime.combine(day, time(6), tzinfo=UTC),
            source="test",
        )
        for day, close in zip(days, closes, strict=True)
    ]


def _path(up: int, down: int, drop: float = 0.97) -> list[float]:
    closes = [100.0 * 1.004**i for i in range(up)]
    for _ in range(down):
        closes.append(closes[-1] * drop)
    return closes


async def _with_bars(repo, symbol: str, closes: list[float], bench: list[float] | None = None):
    await repo.upsert_bars(_bars(symbol, closes, LAST))
    if bench is not None:
        await repo.upsert_bars(_bars("^TWII", bench, LAST))


def _engine_score(bars: list[Bar], day: date, bench: list[Bar] | None = None):
    return QuantSignalEngine().analyze(bars, as_of=day, benchmark_bars=bench)


async def test_signal_uses_the_stock_pages_benchmark_and_the_session_before_the_buy() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    # Rising for 180 sessions, then a crash that starts on the buy day itself.
    sessions = _sessions(LAST, 200)
    crash_from = sessions.index(BUY_DAY)
    closes = [100.0 * 1.004**i for i in range(crash_from)]
    closes += [closes[-1] * 0.93**k for k in range(1, len(sessions) - crash_from + 1)]
    flat = [100.0] * 200
    await _with_bars(repo, SYMBOL, closes, flat)
    stock = _bars(SYMBOL, closes, LAST)
    index = _bars("^TWII", flat, LAST)

    (position,) = (await _service(repo).review(user, account)).positions
    signal = position.signal
    assert signal is not None
    # now: with the benchmark (not the flat 50 of a missing one)
    with_bench = _engine_score(stock, LAST, index)
    without = _engine_score(stock, LAST)
    assert signal.score == round(with_bench.score, 1) and with_bench.score != without.score
    # at the buy: as it could be seen the session BEFORE the buy day, not with the buy day's bar
    before = previous_trading_day(BUY_DAY)
    seen = _engine_score(stock, before, index)
    same_day = _engine_score(stock, BUY_DAY, index)
    assert signal.open_score == round(seen.score, 1) and seen.score != same_day.score
    assert signal.open_action == seen.action.value


def test_benchmark_follows_the_market_of_the_symbol() -> None:
    assert benchmark_for("2330.TW") == "^TWII"
    assert benchmark_for("6488.TWO") == "^TWOII"
    assert benchmark_for("0050.TW") == "^TWII"


async def test_bars_are_read_from_a_bounded_start_once_per_holding() -> None:
    repo = await _repo()
    for extra in ("2330.TW", "2454.TW"):
        await repo.upsert_market_stock_days(
            [
                stock_row(extra, day, close=100.0, name=extra).model_copy(update={"total_net": 0})
                for day in _sessions(LAST, 30)
            ]
        )
    user, account = await _account(repo, cash=30_000_000)
    for symbol in (SYMBOL, "2330.TW", "2454.TW"):
        await _buy(repo, account, lots=1, symbol=symbol)
    calls: list[tuple] = []
    original = repo.list_bars

    async def spy(symbol, *, end=None, start=None):
        calls.append((symbol, start, end))
        return await original(symbol, end=end, start=start)

    stock_rows: list = []
    original_rows = repo.list_market_stock_rows

    async def spy_rows(symbols, dates):
        stock_rows.append((symbols, dates))
        return await original_rows(symbols, dates)

    repo.list_bars = spy
    repo.list_market_stock_rows = spy_rows
    await _service(repo).review(user, account)
    assert calls and all(start is not None for _, start, _ in calls)
    assert all((end - start).days <= 200 + 30 for _, start, end in calls)
    own = [symbol for symbol, _, _ in calls if not symbol.startswith("^")]
    assert sorted(own) == sorted(set(own))  # one read per holding (the buy was recent)
    assert len(stock_rows) == 1  # closes and flows of every holding in one query


async def test_signal_without_history_is_left_out_and_said() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    review = await _service(repo).review(user, account)
    assert review.positions[0].signal is None
    assert any("沒有量化訊號" in note for note in review.notes)


async def test_past_as_of_is_point_in_time() -> None:
    repo = await _repo(close=100.0)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1, day=date(2026, 11, 25))
    service = _service(repo)
    earlier = await service.review(user, account, date(2026, 11, 24))
    assert earlier.positions == [] and earlier.as_of == date(2026, 11, 24)
    assert earlier.cash == 1_000_000
    later = await service.review(user, account, date(2026, 11, 28))  # a Saturday
    assert later.as_of == date(2026, 11, 27) and later.requested_as_of == date(2026, 11, 28)
    assert len(later.positions) == 1 and later.cash == 1_000_000 - 100_142


async def test_sorted_by_severity_then_weight() -> None:
    repo = await _repo(close=94.0)
    await repo.upsert_market_stock_days(
        [
            stock_row("2330.TW", day, close=100.0, name="台積電").model_copy(
                update={"total_net": 0}
            )
            for day in _sessions(LAST, 30)
        ]
    )
    user, account = await _account(repo)
    quiet = await _buy(repo, account, lots=1, symbol="2330.TW")
    await _accept(repo, account, user, quiet, stop=50, target=None)
    hit = await _buy(repo, account, lots=1)
    await _accept(repo, account, user, hit, stop=95, target=None)
    review = await _service(repo).review(user, account)
    assert [p.symbol for p in review.positions] == [SYMBOL, "2330.TW"]
    assert [p.severity for p in review.positions] == ["action", None]
    assert review.summary.quiet == 1 and review.summary.action == 1


def test_opened_holdings_tracks_the_latest_cycle() -> None:
    from uuid import uuid4

    account, first, second = uuid4(), uuid4(), uuid4()

    def fill(order, side, day, shares=1000):
        return PaperFillRecord(
            order_id=order, account_id=account, symbol=SYMBOL, side=side, shares=shares,
            price=Decimal(1), amount=shares, commission=0, tax=0, filled_at=at(day, 10),
            price_source="tick", price_time=at(day, 10),
        )  # fmt: skip

    fills = [
        fill(first, "buy", date(2026, 11, 2)),
        fill(first, "sell", date(2026, 11, 3)),
        fill(second, "buy", date(2026, 11, 9)),
    ]
    assert opened_holdings(fills, through=date(2026, 11, 30)) == {
        SYMBOL: (date(2026, 11, 9), {second})
    }
    assert opened_holdings(fills, through=date(2026, 11, 2)) == {
        SYMBOL: (date(2026, 11, 2), {first})
    }
    assert opened_holdings(fills, through=date(2026, 11, 4)) == {}


# --- the fix round ------------------------------------------------------------------------


def _event(symbol: str, ex: date, kind: str = "ex_dividend", cash=1.0, stock=None) -> DividendEvent:
    return DividendEvent(
        symbol=symbol,
        ex_date=ex,
        kind=kind,
        source="test",
        cash_dividend_per_share=cash,
        stock_dividend_per_share=stock,
        available_at=datetime(2026, 11, 1, tzinfo=UTC),
    )


async def test_as_of_before_the_current_epoch_is_refused() -> None:
    repo = await _repo()
    user, account = await _account(repo, now=at(date(2026, 11, 20), 10))
    service = _service(repo)
    with pytest.raises(PaperInvalid) as error:
        await service.review(user, account, date(2026, 11, 19))
    assert "早於帳戶目前這一期的開始日" in str(error.value) and "2026-11-20" in str(error.value)
    ok = await service.review(user, account, date(2026, 11, 20))  # the start day itself is fine
    assert ok.positions == []


async def test_as_of_before_a_reset_is_refused() -> None:
    repo = await _repo()
    user, account = await _account(repo, now=at(date(2026, 11, 10), 10))
    await _buy(repo, account, lots=1, day=date(2026, 11, 12))
    paper = PaperService(repo, clock=Clock(at(date(2026, 11, 26), 10)))
    await paper.reset_account(user, account, None)
    with pytest.raises(PaperInvalid):
        await _service(repo).review(user, account, date(2026, 11, 13))
    assert (await _service(repo).review(user, account, date(2026, 11, 26))).positions == []


async def test_a_future_as_of_is_the_latest_review() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    service = _service(repo)  # today is LAST
    latest = await service.review(user, account)
    for later in (LAST, LAST + timedelta(days=3)):
        assert (await service.review(user, account, later)).model_dump() == latest.model_dump()


async def test_ex_date_morning_counts_from_today_not_from_the_newest_stored_session() -> None:
    repo = await _repo()  # newest stored session: Tue 12/1
    user, account = await _account(repo)
    await _buy(repo, account, lots=2)
    ex_day = date(2026, 12, 2)
    await repo.upsert_dividend_events(
        [
            _event(SYMBOL, ex_day, cash=1.5),
            _event(SYMBOL, date(2026, 12, 3), cash=2.0),
            _event(SYMBOL, date(2026, 12, 1), cash=9.0),  # already over
        ]
    )
    review = await _service(repo, at(ex_day, 8, 30)).review(user, account)
    assert review.as_of == LAST  # the reviewed session is still the newest stored one
    (position,) = review.positions
    ex = [a for a in position.alerts if a.kind == "ex_date"]
    assert [a.severity for a in ex] == ["watch", "watch"]
    assert ex[0].message.startswith("今天除息") and "NT$3,000" in ex[0].message
    assert "1 個交易日後" in ex[1].message and "NT$4,000" in ex[1].message
    assert not any("2026-12-01" in a.message or "NT$18,000" in a.message for a in ex)
    # the evening before, the same event is one session away
    evening = await _service(repo, at(LAST, 18)).review(user, account)
    texts = [a.message for a in evening.positions[0].alerts if a.kind == "ex_date"]
    assert any(t.startswith("今天除息") for t in texts)  # the 12/1 event is today there
    assert any("1 個交易日後" in t and "NT$3,000" in t for t in texts)


async def test_a_cash_and_a_stock_event_on_one_day_are_both_reported() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=2)
    ex_day = date(2026, 12, 4)
    await repo.upsert_dividend_events(
        [
            _event(SYMBOL, ex_day, "ex_dividend", cash=1.0),
            _event(SYMBOL, ex_day, "ex_rights", cash=None, stock=0.05),
        ]
    )
    (position,) = (await _service(repo).review(user, account)).positions
    messages = [a.message for a in position.alerts if a.kind == "ex_date"]
    assert len(messages) == 2
    assert any("現金股利" in m for m in messages) and any("配 100 股" in m for m in messages)


async def test_a_holding_without_a_stored_close_has_no_close_and_no_level_checks() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    order = await _buy(repo, account, lots=1, symbol="2330.TW")  # no market rows for it
    await _accept(repo, account, user, order, stop=90, target=120)
    (position,) = (await _service(repo).review(user, account)).positions
    assert position.close is None and position.close_date is None
    assert position.stop_distance_pct is None and position.target_distance_pct is None
    assert {"stop_loss", "take_profit"}.isdisjoint(_kinds(position))


async def test_older_holdings_keep_their_stop_beyond_the_newest_200_proposals() -> None:
    repo = await _repo()
    user, account = await _account(repo, cash=50_000_000)
    old = await _buy(repo, account, lots=1, day=date(2026, 11, 20))
    await _accept(repo, account, user, old, stop=97, target=None)
    for _ in range(205):  # newer accepted proposals of other (closed) orders
        other = old.model_copy(update={"id": __import__("uuid").uuid4(), "symbol": "9999.TW"})
        await repo.add_paper_order(other)
        await _accept(repo, account, user, other, stop=1, target=None)
    (position,) = (await _service(repo).review(user, account)).positions
    assert position.stop_loss == 97.0


def _action(account_id, symbol: str, day: date, shares_added: int) -> CorporateActionRecord:
    return CorporateActionRecord(
        account_id=account_id,
        symbol=symbol,
        ex_date=day,
        event_kind="ex_rights",
        entitled_shares=1000,
        shares_added=shares_added,
        ex_at=at(day, 8, 30),
        applied_at=at(day, 8, 30),
        source="test",
        source_available_at=at(day, 8),
    )


def _fill(account, order, symbol, side, day, shares):
    return PaperFillRecord(
        order_id=order, account_id=account, symbol=symbol, side=side, shares=shares,
        price=Decimal(1), amount=shares, commission=0, tax=0, filled_at=at(day, 10),
        price_source="tick", price_time=at(day, 10),
    )  # fmt: skip


def test_opened_holdings_counts_a_stock_dividend() -> None:
    from uuid import uuid4

    account, buy, sell = uuid4(), uuid4(), uuid4()
    fills = [
        _fill(account, buy, SYMBOL, "buy", date(2026, 11, 2), 1000),
        _fill(account, sell, SYMBOL, "sell", date(2026, 11, 10), 1000),
    ]
    bonus = [_action(account, SYMBOL, date(2026, 11, 5), 50)]
    # the book keeps 50 shares: the holding was never closed
    assert opened_holdings(fills, bonus, through=date(2026, 11, 30)) == {
        SYMBOL: (date(2026, 11, 2), {buy})
    }
    # without the bonus the cycle closes (and a later buy starts a new one)
    assert opened_holdings(fills, [], through=date(2026, 11, 30)) == {}
    # a bonus after the through date is not counted yet
    assert opened_holdings(fills, bonus, through=date(2026, 11, 4)) == {
        SYMBOL: (date(2026, 11, 2), {buy})
    }
    assert opened_holdings(fills, bonus, through=date(2026, 11, 20)) == {
        SYMBOL: (date(2026, 11, 2), {buy})
    }


async def test_a_holding_kept_open_by_a_stock_dividend_keeps_its_opening_data() -> None:
    repo = await _repo()
    user, account = await _account(repo)
    order = await _buy(repo, account, lots=1, day=date(2026, 11, 20))
    await _accept(repo, account, user, order, stop=97, target=None)
    await repo.apply_paper_corporate_action(_action(account, SYMBOL, date(2026, 11, 23), 50))
    sold = at(date(2026, 11, 24), 10)
    sell = order.model_copy(update={"id": __import__("uuid").uuid4(), "side": "sell"})
    await repo.add_paper_order(sell)
    fill = _fill(account, sell.id, SYMBOL, "sell", date(2026, 11, 24), 1000)
    assert await repo.apply_paper_fill(fill, ledger_entries(fill, sold), now=sold)
    (position,) = (await _service(repo).review(user, account)).positions
    assert position.shares == 50 and position.opened_on == date(2026, 11, 20)
    assert position.stop_loss == 97.0


def test_by_date_picks_one_row_per_date_the_way_official_rows_does() -> None:
    first = _row(date(2026, 12, 1), 100.0, -1).model_copy(update={"source": "a_source"})
    last = _row(date(2026, 12, 1), 101.0, -2).model_copy(update={"source": "z_source"})
    other = _row(date(2026, 11, 30), 99.0, -3)
    picked = by_date([last, first, other])
    assert picked[date(2026, 12, 1)].close == 101.0 and len(picked) == 2


async def test_two_sources_for_one_date_are_not_double_counted() -> None:
    def flow(day: date) -> int:
        return 300_000 if day < BUY_DAY else -2_000_000

    repo = await _repo(flow=flow)
    # a second source repeats every row: summing both would double each net
    await repo.upsert_market_stock_days(
        [
            _row(day, 100.0, flow(day)).model_copy(update={"source": "z_second"})
            for day in _sessions(LAST, 30)
        ]
    )
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    (position,) = (await _service(repo).review(user, account)).positions
    # volume 10M a session x 20 = 200M, floor 1M. before-buy net is +1.5M (single) so the
    # rule fires on the single count; the message must show the single figure, not double.
    alert = [a for a in position.alerts if a.kind == "flow_reversal"][0]
    assert "買超 1,500 張" in alert.message and "賣超 10,000 張" in alert.message


async def test_the_open_days_own_buying_does_not_count_as_before_the_buy() -> None:
    def flow(day: date) -> int:
        if day == BUY_DAY:
            return 50_000_000  # the buy day itself: published after the close
        return 0 if day < BUY_DAY else -2_000_000

    repo = await _repo(flow=flow)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    assert "flow_reversal" not in _kinds((await _service(repo).review(user, account)).positions[0])


async def test_a_tiny_institutional_net_does_not_trigger() -> None:
    repo = await _repo(flow=lambda day: 100 if day < BUY_DAY else -100)
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    assert "flow_reversal" not in _kinds((await _service(repo).review(user, account)).positions[0])
