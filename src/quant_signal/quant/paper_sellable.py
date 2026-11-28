"""How many shares of one symbol an account may sell right now, per order unit (pure).

One definition used by order placement, fill-time day-trade classification, the positions
table and AI proposals. Per account, symbol and trading day:

* ``old`` = shares held at the start of the day: positions from before today plus the
  bonus shares of a stock dividend booked at 08:30 today. With today's fills it is
  ``held - bought_today + sold_today``.
* Today's **board-lot** buys may be sold today only by board-lot sells, and only when the
  account allows day trading (that pair is the 現股當沖, taxed at the day-trade rate).
* Today's **odd-lot** buys may not be sold today by any unit (盤中零股 is never 當沖).
* **Odd-lot** sells may only sell ``old`` shares.
* A board-lot sell pairs with today's not-yet-sold board-lot buys first when day trading
  is on (the existing tax pairing); the rest comes out of ``old``.

So ``old_remaining = old - odd_sold - max(0, board_sold - board_day_tradable)`` where
``board_day_tradable`` is today's board-lot buys with day trading on, else 0, and
``day_trade_remaining = max(0, board_day_tradable - board_sold)``.

Working sell orders reserve shares so two working sells can never both be accepted against
the same shares:

* a working **odd-lot** sell reserves from ``old_remaining`` (the only pool it may use);
* a working **board-lot** sell reserves from ``day_trade_remaining`` first and only the
  rest from ``old_remaining`` -- the same order the fill uses, so whichever order fills
  first the other still finds its shares.

Then ``odd_shares = old_remaining - reserved_odd - lot_from_old`` and
``lot_shares = old_remaining + day_trade_remaining - reserved_odd - reserved_lot`` (a
board-lot order may use ``lot_shares // 1000`` lots). ``lot_shares >= odd_shares`` always.
"""

from __future__ import annotations

from dataclasses import dataclass

from quant_signal.domain.tw_trading import BOARD_LOT


@dataclass(frozen=True)
class Sellable:
    old: int  # shares held at the start of the day
    old_remaining: int  # of those, not sold yet today
    day_trade_remaining: int  # today's board-lot buys a board-lot sell may still day-trade
    locked_today: int  # today's buys that cannot be sold today by any unit
    reserved_lot: int  # shares of working board-lot sells
    reserved_odd: int  # shares of working odd-lot sells
    lot_shares: int  # sellable now through board-lot orders (in shares, not floored)
    odd_shares: int  # sellable now through odd-lot orders

    @property
    def lot_lots(self) -> int:
        return self.lot_shares // BOARD_LOT

    @property
    def reserved(self) -> int:
        return self.reserved_lot + self.reserved_odd

    def for_unit(self, unit: str) -> int:
        return self.odd_shares if unit == "odd" else self.lot_shares

    def day_trade_qty(self, sell_shares: int) -> int:
        """How many shares of a board-lot sell filling now are 現股當沖."""
        return max(0, min(sell_shares, self.day_trade_remaining))


def sellable(
    *,
    held: int,
    board_bought: int = 0,
    odd_bought: int = 0,
    board_sold: int = 0,
    odd_sold: int = 0,
    allow_day_trade: bool,
    reserved_lot: int = 0,
    reserved_odd: int = 0,
) -> Sellable:
    """The sellable-share figures for one symbol on one trading day (see module doc).

    ``held`` is the current holding; the four ``*_bought`` / ``*_sold`` are today's filled
    shares by order unit; ``reserved_*`` are the shares of working sells by unit.
    """
    old = max(0, held - board_bought - odd_bought + board_sold + odd_sold)
    tradable = board_bought if allow_day_trade else 0
    old_remaining = max(0, old - odd_sold - max(0, board_sold - tradable))
    day_trade_remaining = max(0, tradable - board_sold)
    lot_from_day_trade = min(reserved_lot, day_trade_remaining)
    lot_from_old = reserved_lot - lot_from_day_trade
    odd_shares = max(0, old_remaining - reserved_odd - lot_from_old)
    lot_shares = max(0, old_remaining + day_trade_remaining - reserved_odd - reserved_lot)
    return Sellable(
        old=old,
        old_remaining=old_remaining,
        day_trade_remaining=day_trade_remaining,
        locked_today=odd_bought + (0 if allow_day_trade else board_bought),
        reserved_lot=reserved_lot,
        reserved_odd=reserved_odd,
        lot_shares=lot_shares,
        odd_shares=odd_shares,
    )
