"""Daily holdings review: service over the in-memory repository, point-in-time reads."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from paper_support import Clock, at, new_user, stock_row

from quant_signal.application.paper_jobs import ledger_entries
from quant_signal.application.paper_review import PaperReviewService, opened_holdings
from quant_signal.application.paper_trading import PaperNotFound, PaperService
from quant_signal.domain.models import FactorScores, RiskFlag, SignalSnapshot
from quant_signal.domain.paper import AccountCreate, PaperFillRecord, PaperOrderRecord
from quant_signal.domain.paper_proposals import ProposalRecord
from quant_signal.domain.short_data import DividendEvent
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant.paper_calendar import is_trading_day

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


def _service(repo) -> PaperReviewService:
    return PaperReviewService(repo, clock=Clock(at(LAST, 18)))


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
    assert review.summary.info == 1 and "沒有需要處理" in review.summary.text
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
    assert review.summary.action == 1 and "1 檔需要處理" in review.summary.text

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
        return 100_000 if day <= BUY_DAY else -2_000_000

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


async def test_signal_turn_compares_with_the_day_of_the_buy(monkeypatch) -> None:
    def snapshot(day: date, action: str, score: float) -> SignalSnapshot:
        return SignalSnapshot(
            symbol=SYMBOL,
            as_of=day,
            strategy_version="regime_v1",
            score=score,
            action=action,
            regime="neutral",
            confidence=0.5,
            factors=FactorScores(
                trend=50, momentum=50, volume=50, relative_strength=50, risk_quality=50
            ),
            data_available_at=datetime.combine(day, time(6), tzinfo=UTC),
            observations=100,
        )

    async def fake(service, symbol, day):
        return snapshot(day, "increase", 75) if day == BUY_DAY else snapshot(day, "avoid", 20)

    monkeypatch.setattr(PaperReviewService, "_snapshot", staticmethod(fake))
    repo = await _repo()
    user, account = await _account(repo)
    await _buy(repo, account, lots=1)
    (position,) = (await _service(repo).review(user, account)).positions
    assert position.signal.action == "avoid" and position.signal.open_action == "increase"
    assert _kinds(position)["signal_turn"] == "action"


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
