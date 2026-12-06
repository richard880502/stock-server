"""Postgres aggregation for the weekly sector flow view, mixed into ``PostgresQuantRepository``.

Everything is grouped in SQL (week and industry), so a 26-week request never moves
per-stock rows into Python. Behaves like ``memory_sector_flow.MemorySectorFlowMixin``.
Helpers are prefixed ``_flow_``.

Conventions match the sector rotation view: institutional value is net shares times that
day's close; a stock's return over a span chains its daily returns, each measured as
``change`` against the exchange's reference price (already adjusted on ex-dividend days,
dividends excluded), not against the previous close; the turnover-weighted return weights a
stock by its mean daily turnover.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.sector_flow_ports import (
    ConcentrationRow,
    GroupWeekRow,
    HolderChangeRow,
    HolderChanges,
    MarketWeekRow,
    StockFlowRow,
)

TAIPEI = ZoneInfo("Asia/Taipei")
_FAR_FUTURE = date(9999, 12, 31)

# One row per (week, stock): daily rows folded to the week, with the industry attached.
_WEEKLY_STOCKS = """
    SELECT d.symbol,
           date_trunc('week', d.trading_date::timestamp)::date AS week,
           i.industry_code AS code,
           max(i.industry_name) AS name,
           sum(d.turnover_value) AS turnover,
           avg(d.turnover_value) AS mean_turnover,
           sum(d.turnover_value) FILTER (WHERE d.total_net IS NOT NULL) AS flow_turnover,
           sum(d.foreign_net * d.close) AS foreign_value,
           sum(d.trust_net * d.close) AS trust_value,
           sum(d.dealer_net * d.close) AS dealer_value,
           sum(d.total_net * d.close) AS total_value,
           CASE WHEN count(*) FILTER (WHERE d.close > 0 AND d.close - d.change > 0) > 0
                THEN exp(sum(ln(d.close / (d.close - d.change)))
                         FILTER (WHERE d.close > 0 AND d.close - d.change > 0)) - 1
           END AS week_return
    FROM market_stock_daily d
    JOIN market_industries i ON i.symbol = d.symbol
    WHERE d.trading_date >= :start AND d.trading_date <= :end AND d.available_at <= :known_by
    GROUP BY d.symbol, week, i.industry_code
"""

_GROUPS = f"""
    WITH per_stock AS ({_WEEKLY_STOCKS})
    SELECT week, code, max(name), count(*),
           sum(turnover), coalesce(sum(flow_turnover), 0),
           sum(foreign_value), sum(trust_value), sum(dealer_value), sum(total_value),
           avg(week_return) * 100,
           sum(week_return * mean_turnover) FILTER (WHERE week_return IS NOT NULL)
               / nullif(sum(mean_turnover) FILTER (WHERE week_return IS NOT NULL), 0) * 100
    FROM per_stock
    GROUP BY week, code
    ORDER BY week, code
"""

_MARKET = """
    SELECT date_trunc('week', d.trading_date::timestamp)::date AS week,
           sum(d.turnover_value),
           coalesce(sum(d.turnover_value) FILTER (WHERE i.symbol IS NULL), 0),
           array_agg(DISTINCT d.trading_date ORDER BY d.trading_date),
           array_agg(DISTINCT d.trading_date ORDER BY d.trading_date)
               FILTER (WHERE d.market = 'TW'),
           array_agg(DISTINCT d.trading_date ORDER BY d.trading_date)
               FILTER (WHERE d.market = 'TWO')
    FROM market_stock_daily d
    LEFT JOIN market_industries i ON i.symbol = d.symbol
    WHERE d.trading_date >= :start AND d.trading_date <= :end AND d.available_at <= :known_by
    GROUP BY week
    ORDER BY week
"""

_WEEKS = """
    SELECT DISTINCT date_trunc('week', t.trading_date::timestamp)::date AS week
    FROM (
        SELECT trading_date FROM market_stock_daily
        WHERE trading_date <= :end AND trading_date >= :floor AND available_at <= :known_by
        GROUP BY trading_date ORDER BY trading_date DESC LIMIT :sessions
    ) t
    ORDER BY week DESC
    LIMIT :weeks
"""

_HOLDERS = """
    WITH obs AS (
        SELECT symbol, data_date, pct_ge400, total_shares
        FROM shareholding_distribution_weekly
        WHERE data_date >= :start AND data_date <= :end AND available_at <= :known_by
    ),
    first_obs AS (
        SELECT DISTINCT ON (symbol) symbol, data_date, pct_ge400
        FROM obs ORDER BY symbol, data_date ASC
    ),
    last_obs AS (
        SELECT DISTINCT ON (symbol) symbol, data_date, pct_ge400, total_shares
        FROM obs ORDER BY symbol, data_date DESC
    ),
    newest_close AS (
        SELECT DISTINCT ON (symbol) symbol, name, close
        FROM market_stock_daily
        WHERE trading_date >= (SELECT max(data_date) FROM obs) - 14
          AND trading_date <= :end AND available_at <= :known_by
        ORDER BY symbol, trading_date DESC
    ),
    contrib AS (
        SELECT i.industry_code AS code, f.symbol, c.name,
               (l.pct_ge400 - f.pct_ge400) * l.total_shares * c.close AS part,
               l.total_shares * c.close AS weight
        FROM first_obs f
        JOIN last_obs l ON l.symbol = f.symbol AND l.data_date > f.data_date
        JOIN market_industries i ON i.symbol = f.symbol
        JOIN newest_close c ON c.symbol = f.symbol AND c.close > 0
    ),
    ranked AS (
        SELECT code, symbol, name, part, weight,
               row_number() OVER (PARTITION BY code ORDER BY abs(part) DESC, symbol) AS rn,
               sum(abs(part)) OVER (PARTITION BY code) AS gross
        FROM contrib
    )
    SELECT code, sum(part) / nullif(sum(weight), 0), count(*),
           max(symbol) FILTER (WHERE rn = 1), max(name) FILTER (WHERE rn = 1),
           max(abs(part) / nullif(gross, 0)) FILTER (WHERE rn = 1)
    FROM ranked
    GROUP BY code
    ORDER BY code
"""

_HOLDER_COVERAGE = """
    SELECT count(DISTINCT data_date), min(data_date), max(data_date)
    FROM shareholding_distribution_weekly
    WHERE data_date >= :start AND data_date <= :end AND available_at <= :known_by
"""

_CONCENTRATION = """
    WITH per_stock AS (
        SELECT d.symbol, i.industry_code AS code, max(d.name) AS name,
               sum(d.total_net * d.close) AS net
        FROM market_stock_daily d
        JOIN market_industries i ON i.symbol = d.symbol
        WHERE d.trading_date >= :start AND d.trading_date <= :end
          AND d.available_at <= :known_by AND d.total_net IS NOT NULL
        GROUP BY d.symbol, i.industry_code
    ),
    ranked AS (
        SELECT code, symbol, name, abs(net) AS size,
               row_number() OVER (PARTITION BY code ORDER BY abs(net) DESC, symbol) AS rn,
               sum(abs(net)) OVER (PARTITION BY code) AS gross
        FROM per_stock
    )
    SELECT code, symbol, name, size / gross FROM ranked WHERE rn = 1 AND gross > 0
    ORDER BY code
"""

_STOCKS = """
    SELECT d.symbol, max(d.name), max(d.market),
           (array_agg(d.close ORDER BY d.trading_date DESC))[1],
           coalesce(sum(d.total_net * d.close), 0),
           coalesce(sum(d.turnover_value) FILTER (WHERE d.total_net IS NOT NULL), 0),
           sum(d.turnover_value),
           CASE WHEN count(*) FILTER (WHERE d.close > 0 AND d.close - d.change > 0) > 0
                THEN (exp(sum(ln(d.close / (d.close - d.change)))
                         FILTER (WHERE d.close > 0 AND d.close - d.change > 0)) - 1) * 100
           END
    FROM market_stock_daily d
    JOIN market_industries i ON i.symbol = d.symbol AND i.industry_code = :code
    WHERE d.trading_date >= :start AND d.trading_date <= :end AND d.available_at <= :known_by
    GROUP BY d.symbol
    HAVING count(d.total_net) > 0
"""


class SectorFlowRepositoryMixin:
    session: AsyncSession

    @staticmethod
    def _flow_params(start: date, end: date | None, known_by: datetime) -> dict:
        return {"start": start, "end": end or _FAR_FUTURE, "known_by": known_by}

    async def sector_flow_weeks(
        self, *, end: date | None, known_by: datetime, limit: int
    ) -> list[date]:
        # A week holds at most five sessions, so ``limit * 5`` of them reach back far enough.
        # The date floor keeps the scan on the trading_date index however old the table is.
        reference = end or known_by.date()
        params = {
            "end": end or _FAR_FUTURE,
            "floor": reference - timedelta(days=limit * 7 + 21),
            "known_by": known_by,
            "sessions": limit * 5,
            "weeks": limit,
        }
        return list((await self.session.execute(text(_WEEKS), params)).scalars().all())

    async def sector_flow_market(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[MarketWeekRow]:
        rows = await self.session.execute(text(_MARKET), self._flow_params(start, end, known_by))
        return [
            MarketWeekRow(
                week,
                float(turnover),
                float(unclassified),
                list(sessions),
                list(tw or []),
                list(two or []),
            )
            for week, turnover, unclassified, sessions, tw, two in rows.all()
        ]

    async def sector_flow_groups(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[GroupWeekRow]:
        rows = await self.session.execute(text(_GROUPS), self._flow_params(start, end, known_by))
        return [GroupWeekRow(*row) for row in rows.all()]

    async def sector_flow_classification_date(self) -> date | None:
        newest = (
            await self.session.execute(text("SELECT max(available_at) FROM market_industries"))
        ).scalar()
        return newest.astimezone(TAIPEI).date() if newest is not None else None

    async def sector_flow_concentration(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> list[ConcentrationRow]:
        params = self._flow_params(start, end, known_by)
        rows = await self.session.execute(text(_CONCENTRATION), params)
        return [
            ConcentrationRow(code, symbol, name, float(share))
            for code, symbol, name, share in rows.all()
        ]

    async def sector_flow_holders(
        self, *, start: date, end: date | None, known_by: datetime
    ) -> HolderChanges:
        params = self._flow_params(start, end, known_by)
        coverage = (await self.session.execute(text(_HOLDER_COVERAGE), params)).one()
        rows = await self.session.execute(text(_HOLDERS), params)
        return HolderChanges(
            weeks_available=int(coverage[0]),
            first_date=coverage[1],
            last_date=coverage[2],
            groups=[
                HolderChangeRow(code, float(change), int(count), symbol, name, share)
                for code, change, count, symbol, name, share in rows.all()
                if change is not None
            ],
        )

    async def sector_flow_stocks(
        self, *, code: str, start: date, end: date | None, known_by: datetime
    ) -> list[StockFlowRow]:
        params = {**self._flow_params(start, end, known_by), "code": code}
        rows = await self.session.execute(text(_STOCKS), params)
        return [StockFlowRow(*row) for row in rows.all()]
