"""AI proposals in odd lots: sized in shares when no board lot fits, sells of odd holdings,
and accepting them as odd-lot orders (in-memory repository, fake model)."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from paper_proposal_support import SYMBOL, answer, give_position, harness
from paper_support import FRI, THU, at
from test_paper_odd_lots import give

from quant_signal.application.paper_trading import PaperConflict
from quant_signal.domain.paper import AccountPatch, OrderRequest, TransferRequest
from quant_signal.quant.paper_proposal import Limits

D = Decimal


def odd_request(proposal, **overrides) -> OrderRequest:
    base = {
        "symbol": proposal.symbol,
        "side": proposal.order.side,
        "order_type": "limit",
        "limit_price": D(str(proposal.order.limit_price)),
        "unit": "odd",
        "shares": proposal.order.shares,
        "proposal_id": proposal.id,
    }
    base.update(overrides)
    return OrderRequest(**base)


async def test_a_buy_that_cannot_afford_a_lot_becomes_an_odd_lot_proposal() -> None:
    # NT$100,000 equity, 20% position cap: 20,000 of room, one lot costs 100,000
    h = await harness(answer(), initial_cash=100_000)
    proposal = await h.create()
    order = proposal.order
    assert order is not None
    assert order.model_dump() == {
        "side": "buy",
        "order_type": "limit",
        "limit_price": 100.0,
        "lots": 0,
        "unit": "odd",
        "shares": 200,  # 20,000 / 100: the largest count under the position cap
        "est_amount": 20_000,
    }
    info = [c for c in proposal.checks if c.code == "odd_lot"]
    assert [(c.level, c.message) for c in info] == [("info", "資金不足一張，改以零股 200 股提案")]
    assert not [c for c in proposal.checks if c.level == "blocked"]
    assert proposal.sizing.risk_amount is not None and proposal.sizing.position_pct == 0.2
    stored = await h.repo.get_paper_proposal(proposal.id)
    assert (stored.unit, stored.lots, stored.shares) == ("odd", 0, 200)


async def set_cash(h, target: int) -> None:
    """Withdraw down to ``target`` cash (a ledger posting, never an in-place edit)."""
    cash = await h.repo.paper_cash(h.account_id, 0)
    await h.paper.transfer(
        h.user,
        h.account_id,
        TransferRequest(direction="out", amount=cash - target, request_id=uuid4()),
    )


async def test_odd_shares_are_at_most_999_and_cash_can_bind() -> None:
    h = await harness(answer(entry_price=100, stop_loss=None), initial_cash=1_000_000)
    await set_cash(h, 100_100)  # a lot reserves 100,142; 999 shares reserve 100,042
    h.service.limits = Limits(D("1"), D("1"))
    proposal = await h.create()
    assert (proposal.order.unit, proposal.order.lots, proposal.order.shares) == ("odd", 0, 999)
    await set_cash(h, 1_000)  # 9 shares: 900 + NT$1 = 901; 10 shares: 1,001 > 1,000
    smaller = await h.create()
    assert (smaller.order.unit, smaller.order.shares) == ("odd", 9)


async def test_a_lot_is_still_proposed_when_one_fits() -> None:
    h = await harness(answer(), initial_cash=5_000_000)
    proposal = await h.create()
    order = proposal.order
    assert (order.unit, order.lots, order.shares) == ("lot", 5, 5000)
    assert "odd_lot" not in [c.code for c in proposal.checks]


async def test_the_risk_cap_limits_odd_shares_too() -> None:
    # 100,000 equity, 2% risk = 2,000: with a stop at 60 each share risks 40 plus costs
    h = await harness(answer(entry_price=100, stop_loss=60), initial_cash=100_000)
    h.service.limits = Limits(D("1"), D("0.02"))  # the position cap no longer binds
    proposal = await h.create()
    assert proposal.order.unit == "odd" and 0 < proposal.order.shares < 50
    assert proposal.sizing.risk_amount <= 2_000
    more = proposal.order.shares + 1
    from quant_signal.quant.paper_proposal import round_trip_risk

    over = round_trip_risk(
        more, D("100"), D("60"), symbol=SYMBOL, discount=D("1.0"), min_commission=1
    )
    assert over > 2_000  # one more share would break the cap


async def test_not_even_one_share_keeps_the_proposal_blocked() -> None:
    h = await harness(answer(), initial_cash=100_000)
    h.service.limits = Limits(D("0.0001"), D("0.02"))  # 10 of room
    proposal = await h.create()
    assert proposal.order is None and proposal.action == "buy"
    assert [c.code for c in proposal.checks if c.level == "blocked"] == ["blocked_position_cap"]
    assert "odd_lot" not in [c.code for c in proposal.checks]
    stored = await h.repo.get_paper_proposal(proposal.id)
    assert (stored.unit, stored.lots, stored.shares) == (None, None, None)


async def test_accepting_an_odd_proposal_places_an_odd_order_from_the_ai() -> None:
    h = await harness(answer(), initial_cash=100_000)
    proposal = await h.create()
    h.clock.now = at(FRI, 10, 30)
    order = await h.paper.place_order(h.user, h.account_id, odd_request(proposal))
    assert order.source == "ai" and order.status == "working"
    assert (order.unit, order.lots, order.shares) == ("odd", 0, 200)
    assert order.reserved_cash == 20_000 + 28  # floor(28.5)
    accepted = await h.service.get(h.user, h.account_id, proposal.id)
    assert accepted.status == "accepted" and accepted.order_id == order.id
    with pytest.raises(PaperConflict):
        await h.paper.place_order(h.user, h.account_id, odd_request(proposal))


async def test_accepting_with_the_wrong_unit_conflicts_and_edited_shares_win() -> None:
    h = await harness(answer(), initial_cash=100_000)
    proposal = await h.create()
    with pytest.raises(PaperConflict, match="單位"):
        await h.paper.place_order(
            h.user,
            h.account_id,
            OrderRequest(
                symbol=proposal.symbol,
                side="buy",
                order_type="limit",
                limit_price=D("100"),
                lots=1,
                proposal_id=proposal.id,
            ),
        )
    assert (await h.service.get(h.user, h.account_id, proposal.id)).status == "pending"
    order = await h.paper.place_order(h.user, h.account_id, odd_request(proposal, shares=150))
    assert order.shares == 150 and order.source == "ai"


async def test_a_board_lot_proposal_cannot_be_accepted_as_odd() -> None:
    h = await harness(answer())
    proposal = await h.create()
    assert proposal.order.unit == "lot"
    with pytest.raises(PaperConflict, match="單位"):
        await h.paper.place_order(h.user, h.account_id, odd_request(proposal, shares=10, lots=0))


async def test_sell_proposal_for_an_odd_holding() -> None:
    h = await harness(answer(action="sell", entry_price=100, stop_loss=None, take_profit=None))
    await give(h.repo, h.account_id, "buy", 50, "100", at(THU, 10, 0))
    proposal = await h.create()
    order = proposal.order
    assert (order.side, order.unit, order.lots, order.shares) == ("sell", "odd", 0, 25)
    assert order.est_amount == 2_500  # "normal" sells half of 50 shares
    assert "odd_lot" in [c.code for c in proposal.checks]
    assert proposal.sizing.position_lots == 0
    full = await harness(
        answer(action="sell", entry_price=100, size_hint="full", stop_loss=None, take_profit=None)
    )
    await give(full.repo, full.account_id, "buy", 50, "100", at(THU, 10, 0))
    assert (await full.create()).order.shares == 50


async def test_sell_of_one_lot_with_a_small_hint_is_one_board_lot() -> None:
    for hint in ("small", "normal"):
        h = await harness(
            answer(action="sell", entry_price=100, size_hint=hint, stop_loss=None, take_profit=None)
        )
        await give_position(h.repo, h.account_id, lots=1)
        order = (await h.create()).order
        assert (order.unit, order.lots, order.shares) == ("lot", 1, 1000), hint


async def test_a_mixed_holding_sells_board_lots_not_a_mix() -> None:
    h = await harness(
        answer(action="sell", entry_price=100, size_hint="full", stop_loss=None, take_profit=None)
    )
    await give(h.repo, h.account_id, "buy", 3000, "100", at(THU, 10, 0))
    await give(h.repo, h.account_id, "buy", 50, "100", at(THU, 10, 1))
    order = (await h.create()).order
    assert (order.unit, order.lots, order.shares) == ("lot", 3, 3000)  # the 50 stay for later


async def test_accepting_an_odd_sell_proposal() -> None:
    h = await harness(answer(action="sell", entry_price=100, stop_loss=None, take_profit=None))
    await give(h.repo, h.account_id, "buy", 50, "100", at(THU, 10, 0))
    proposal = await h.create()
    order = await h.paper.place_order(h.user, h.account_id, odd_request(proposal))
    assert (order.source, order.unit, order.shares, order.status) == ("ai", "odd", 25, "working")


async def test_a_sell_proposal_leaves_todays_odd_buys_locked() -> None:
    h = await harness(answer(action="sell", entry_price=100, stop_loss=None, take_profit=None))
    await h.paper.update_account(h.user, h.account_id, AccountPatch(allow_day_trade=True))
    await give(h.repo, h.account_id, "buy", 50, "100", at(FRI, 9, 30))
    proposal = await h.create()
    assert proposal.order is None  # odd lots are never day-traded
    assert [c.code for c in proposal.checks if c.level == "blocked"] == ["blocked_not_sellable"]
