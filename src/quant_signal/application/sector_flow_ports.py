"""Storage contract for the weekly sector flow view (Postgres and in-memory twins).

Both stores answer the same five questions from the whole-market daily table: which ISO
weeks exist, what the market traded each week, and per industry group and week the
turnover, the institutional net buying (shares times close, summed) and the return. The
Postgres version aggregates in SQL; the in-memory twin does it in Python and is the
reference the Postgres test compares against.

``known_by`` is the point-in-time cut-off: rows whose ``available_at`` is later are ignored.
Weeks are identified by their Monday.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import NamedTuple, Protocol

from quant_signal.domain.models import MarketDataVersion, SyncJobKind


class MarketWeekRow(NamedTuple):
    """Whole-market totals of one ISO week."""

    week_start: date
    turnover_value: float
    # Turnover of stocks that have no industry (the share the groups cannot account for).
    unclassified_turnover: float
    # Sessions with rows from any market; the per-market lists let the service tell a finished
    # week from one whose TWSE or TPEx rows have not arrived (``None``: same as ``sessions``).
    sessions: list[date]
    tw_sessions: list[date] | None = None
    two_sessions: list[date] | None = None


class GroupWeekRow(NamedTuple):
    """One industry group in one week. Net values are None when no stock reported."""

    week_start: date
    code: str
    name: str
    stock_count: int
    turnover_value: float
    # Turnover of the stock-days whose institutional report is published.
    flow_turnover: float
    foreign_net_value: float | None
    trust_net_value: float | None
    dealer_net_value: float | None
    total_net_value: float | None
    return_equal_pct: float | None
    return_weighted_pct: float | None


class HolderChangeRow(NamedTuple):
    """Weighted change of the >400-lot holder share of one group, in points."""

    code: str
    change_pts: float
    stock_count: int
    # The stock that contributes most to the change (by absolute weighted contribution) and
    # its share of the sum of absolute contributions.
    top_symbol: str | None = None
    top_name: str | None = None
    top_share: float | None = None


class ConcentrationRow(NamedTuple):
    """The stock with the largest absolute institutional net value in a group."""

    code: str
    symbol: str
    name: str
    # Its share of the sum of the group's stocks' absolute net values (0 to 1).
    share: float


class HolderChanges(NamedTuple):
    weeks_available: int
    first_date: date | None
    last_date: date | None
    groups: list[HolderChangeRow]


class StockFlowRow(NamedTuple):
    symbol: str
    name: str
    market: str
    close: float
    net_value: float
    flow_turnover: float
    turnover_value: float
    return_pct: float | None


class SectorFlowRepository(Protocol):
    cache_namespace: str

    async def market_data_version(self) -> MarketDataVersion: ...

    async def has_active_sync_job(self, kind: SyncJobKind) -> bool: ...

    async def sector_flow_weeks(
        self, *, end: date | None, known_by: datetime, limit: int
    ) -> list[date]:
        """The Mondays of the newest ``limit`` weeks that have a published session on or
        before ``end``, newest first."""
        ...

    async def sector_flow_market(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[MarketWeekRow]:
        """Whole-market turnover and sessions per week, oldest first."""
        ...

    async def sector_flow_groups(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[GroupWeekRow]:
        """Per industry group and week, over stocks that have an industry."""
        ...

    async def sector_flow_classification_date(self) -> date | None:
        """The date of the industry classification in use (newest ``available_at``)."""
        ...

    async def sector_flow_concentration(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[ConcentrationRow]:
        """Per group: the stock with the largest absolute net institutional value."""
        ...

    async def sector_flow_holders(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> HolderChanges:
        """Per group: change of the >400-lot holder share from each stock's first to its
        last weekly observation in the window (stocks with two or more), weighted by market
        value at the newest close."""
        ...

    async def sector_flow_stocks(
        self, *, code: str, start: date, end: date | None, known_by: datetime
    ) -> list[StockFlowRow]:
        """Every stock of one group with its cumulative institutional net value over the window."""
        ...
