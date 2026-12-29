"""Price context for paper trading, read only from our own storage.

``quote_latest`` (live ticks / 10-minute snapshots), ``market_stock_daily`` (official
daily rows of ordinary stocks) and ``etf_daily`` (official daily rows of ETFs). Nothing
here talks to a broker or the Shioaji SDK.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from quant_signal.application.paper_ports import PaperRepository
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.paper import PaperAccountRecord, SnapshotRecord
from quant_signal.infrastructure.db.prices import LatestQuote
from quant_signal.quant.paper_calendar import (
    SESSION_CLOSE,
    TAIPEI,
    in_session,
    local,
)
from quant_signal.quant.paper_matching import past_session_reference, to_price
from quant_signal.quant.point_in_time import select_latest_records

D = Decimal
STALE_TICK_SECONDS = 120
VOLUME_SESSIONS = 20
SYMBOL_RE = re.compile(r"^\d{4,6}[A-Z]?(\.TWO?)?$")


@dataclass(frozen=True)
class MarketView:
    """Everything known about one symbol's prices right now."""

    symbol: str
    name: str | None
    market: str
    official_close: Decimal | None
    official_prev: Decimal | None
    official_open: Decimal | None
    official_date: date | None
    avg_volume_shares: float | None
    quote: LatestQuote | None

    @property
    def known(self) -> bool:
        return self.name is not None

    @property
    def quote_date(self) -> date | None:
        return None if self.quote is None else local(self.quote.trade_time).date()


@dataclass(frozen=True)
class PriceInfo:
    price: Decimal
    time: datetime | None
    delayed: bool
    reference: Decimal | None  # previous close for the day-change figure


def market_of(symbol: str) -> str:
    return "TWO" if symbol.endswith(".TWO") else "TW"


def delayed(quote: LatestQuote | None, now: datetime) -> bool:
    """Only meaningful while trades can print: a tick older than 2 minutes, a 10-minute
    snapshot or no quote at all means we are not following the symbol live."""
    if not in_session(now):
        return False
    if quote is None or quote.source != "tick":
        return True
    return (now - quote.trade_time).total_seconds() > STALE_TICK_SECONDS


def price_info(view: MarketView, now: datetime) -> PriceInfo | None:
    quote, official = view.quote, view.official_close
    official_date, quote_date = view.official_date, view.quote_date
    if official is not None and official_date is not None:
        if quote is None or quote_date is None or official_date >= quote_date:
            closed_at = datetime.combine(official_date, SESSION_CLOSE, TAIPEI)
            return PriceInfo(official, closed_at, delayed(quote, now), view.official_prev)
    if quote is not None:
        reference = (
            D(str(quote.reference))
            if quote.reference
            else (official if official is not None else None)
        )
        return PriceInfo(to_price(quote.price), quote.trade_time, delayed(quote, now), reference)
    return None


async def _official_rows(
    repo: PaperRepository,
    symbols: list[str],
    *,
    as_of: date | None,
    stock_sessions: int,
    etf_sessions: int,
) -> dict[str, list]:
    """Official daily rows per symbol, oldest first: stocks from ``market_stock_daily``,
    ETFs (never present there) from ``etf_daily``. Rows share the fields paper reads."""
    stocks = [s for s in symbols if not is_etf_symbol(s)]
    etfs = [s for s in symbols if is_etf_symbol(s)]
    rows: list = []
    if stocks:
        dates = await repo.list_market_trading_dates(None, as_of=as_of, limit=stock_sessions)
        rows += await repo.list_market_stock_rows(stocks, dates) if dates else []
    if etfs:
        rows += await repo.list_etf_rows(etfs, as_of=as_of, sessions=etf_sessions)
    by_symbol: dict[str, list] = {}
    for row in rows:
        by_symbol.setdefault(row.symbol, []).append(row)
    for history in by_symbol.values():
        history.sort(key=lambda r: (r.trading_date, r.source))
    return by_symbol


async def load_market(
    repo: PaperRepository, symbols: list[str], *, with_volume: bool = False
) -> dict[str, MarketView]:
    wanted = sorted({s.upper() for s in symbols})
    if not wanted:
        return {}
    sessions = VOLUME_SESSIONS if with_volume else 3
    by_symbol = await _official_rows(
        repo, wanted, as_of=None, stock_sessions=sessions, etf_sessions=sessions
    )
    quotes = await repo.latest_quotes(wanted)
    views: dict[str, MarketView] = {}
    for symbol in wanted:
        history = by_symbol.get(symbol, [])
        newest = history[-1] if history else None
        volumes = [r.volume for r in history]
        views[symbol] = MarketView(
            symbol=symbol,
            name=None if newest is None else newest.name,
            market=market_of(symbol) if newest is None else newest.market,
            official_close=None if newest is None else to_price(newest.close),
            official_prev=(
                None
                if newest is None
                else to_price(newest.close - newest.change)
                if newest.close - newest.change > 0
                else None
            ),
            official_open=None if newest is None else to_price(newest.open),
            official_date=None if newest is None else newest.trading_date,
            avg_volume_shares=(sum(volumes) / len(volumes)) if with_volume and volumes else None,
            quote=quotes.get(symbol),
        )
    return views


async def official_closes_on(
    repo: PaperRepository, symbols: list[str], day: date
) -> dict[str, Decimal]:
    """Official close of exactly ``day`` for each symbol that has a row for it."""
    wanted = sorted({s.upper() for s in symbols})
    if not wanted:
        return {}
    stocks = [s for s in wanted if not is_etf_symbol(s)]
    etfs = [s for s in wanted if is_etf_symbol(s)]
    closes: dict[str, Decimal] = {}
    if stocks:
        for row in await repo.list_market_stock_rows(stocks, [day]):
            closes[row.symbol] = to_price(row.close)
    if etfs:
        for row in await repo.list_etf_rows(etfs, as_of=day, sessions=1):
            if row.trading_date == day:
                closes[row.symbol] = to_price(row.close)
    return closes


async def past_references(
    repo: PaperRepository, symbols: list[str], day: date
) -> dict[str, Decimal]:
    """Reference prices of the finished session ``day``, from official daily rows only.

    ``close - change`` of that day's own row, else the newest official close before it.
    Symbols with neither are left out.
    """
    wanted = sorted({s.upper() for s in symbols})
    if not wanted:
        return {}
    by_symbol = await _official_rows(repo, wanted, as_of=day, stock_sessions=3, etf_sessions=3)
    found: dict[str, Decimal] = {}
    for symbol, history in by_symbol.items():
        own = [r for r in history if r.trading_date == day]
        before = [r for r in history if r.trading_date < day]
        reference = past_session_reference(
            day_close=to_price(own[-1].close) if own else None,
            day_change=to_price(own[-1].change) if own else None,
            prior_close=to_price(before[-1].close) if before else None,
        )
        if reference is not None:
            found[symbol] = reference
    return found


def account_start_date(account: PaperAccountRecord) -> date:
    return local(account.reset_at or account.created_at).date()


async def benchmark_closes(
    repo: PaperRepository, start: date, end: date | None = None
) -> dict[date, float]:
    """TAIEX closes (market TW) by trading date in ``[start, end]``.

    The market table can hold several rows per date (sources, revisions, and demo seed
    rows). The rows are chosen exactly as the engine does, ``select_latest_records``: real
    sources beat ``synthetic_demo``, then the highest revision. The whole history up to
    ``end`` is read first because that rule looks at how many real dates exist. Days those
    rows lack are taken from the stored index closes.
    """
    observations = await repo.list_market_observations("TW", end=end)
    closes = {
        item.trading_date: item.index_close
        for item in select_latest_records(observations)
        if item.trading_date >= start
    }
    # The day's market observation is only written in the evening (it waits for the flows and
    # the margin figures), hours after the exchange publishes the index close itself. That
    # close is stored on its own in ``index_daily``; it fills the days the observations do not
    # cover yet, and never replaces one they do.
    for row in await repo.list_index_closes("TW", end=end or date.max):
        if row.trading_date >= start:
            closes.setdefault(row.trading_date, row.close)
    return dict(sorted(closes.items()))


def previous_snapshot(snapshots: list[SnapshotRecord], before: date) -> SnapshotRecord | None:
    older = [s for s in snapshots if s.trading_date < before]
    return older[-1] if older else None


def readable(account: PaperAccountRecord | None, user_id: UUID, *, site_accounts: bool) -> bool:
    """Whether ``user_id`` may see the account: their own, and with ``site_accounts`` the
    site's too. Seeing is not changing: see ``PaperService._own``."""
    if account is None or account.archived:
        return False
    return account.user_id == user_id or (site_accounts and account.is_site_account)
