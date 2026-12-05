"""Price inputs of the announcement-and-coverage timeline (read only).

Private helpers are prefixed ``_tl_`` so this mixin never collides with the others.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.timeline import TimelinePrices
from quant_signal.infrastructure.db.models import MarketStockDayRow

_TL_TAIPEI = ZoneInfo("Asia/Taipei")
# A daily move beyond this (a new listing's first days) is left out of the market average.
MARKET_MEAN_MAX_MOVE = 0.2


class TimelineRepositoryMixin:
    session: AsyncSession

    @staticmethod
    def _tl_filters(start: date | None, as_of: date) -> list:
        cls = MarketStockDayRow
        cutoff = datetime.combine(as_of, time.max, _TL_TAIPEI)
        filters = [cls.trading_date <= as_of, cls.available_at <= cutoff]
        if start is not None:
            filters.append(cls.trading_date >= start)
        return filters

    async def timeline_prices(
        self, symbols: list[str], start: date, as_of: date
    ) -> TimelinePrices:
        """Closes and changes of ``symbols`` and the equal-weight mean daily return of every
        listed stock, per session in ``[start, as_of]`` known by the end of ``as_of``."""
        cls = MarketStockDayRow
        wanted = sorted({s.upper() for s in symbols})
        stock: dict[str, dict[date, tuple[date, float, float]]] = {}
        if wanted:
            statement = (
                select(cls.symbol, cls.trading_date, cls.close, cls.change)
                .where(cls.symbol.in_(wanted), *self._tl_filters(start, as_of))
                .order_by(cls.symbol, cls.trading_date)
            )
            for symbol, day, close, change in (await self.session.execute(statement)).all():
                stock.setdefault(symbol, {})[day] = (day, close, change)
        previous = cls.close - cls.change
        market_statement = (
            select(cls.trading_date, func.avg(cls.change / previous))
            .where(
                previous > 0,
                func.abs(cls.change) <= MARKET_MEAN_MAX_MOVE * previous,
                *self._tl_filters(start, as_of),
            )
            .group_by(cls.trading_date)
            .order_by(cls.trading_date)
        )
        market = {
            day: float(mean)
            for day, mean in (await self.session.execute(market_statement)).all()
            if mean is not None
        }
        return TimelinePrices(
            stock={s: sorted(rows.values()) for s, rows in stock.items()}, market=market
        )

    async def timeline_names(self, symbols: list[str], as_of: date) -> dict[str, str]:
        """Each symbol's name on its newest session known by the end of ``as_of``."""
        wanted = sorted({s.upper() for s in symbols})
        if not wanted:
            return {}
        cls = MarketStockDayRow
        statement = (
            select(cls.symbol, cls.name)
            .where(cls.symbol.in_(wanted), *self._tl_filters(None, as_of))
            .distinct(cls.symbol)
            .order_by(cls.symbol, cls.trading_date.desc())
        )
        return {symbol: name for symbol, name in (await self.session.execute(statement)).all()}
