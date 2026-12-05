"""Price inputs of the announcement-and-coverage timeline (read only).

Private helpers are prefixed ``_tl_`` so this mixin never collides with the others.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from quant_signal.domain.models import MarketEvent
from quant_signal.infrastructure.db.models import MarketEventRow, MarketStockDayRow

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

    @classmethod
    def _tl_one_row_per_day(cls, start: date | None, as_of: date, symbols: list[str] | None):
        """Subquery with one row per (symbol, trading_date).

        ``market_stock_daily`` is keyed by (symbol, trading_date, source), so a second source
        would double count; the newest ``available_at`` wins (then the source name), the same
        choice as the in-memory twin. Bounded by trading date (primary key prefix
        ``(symbol, trading_date)`` for a symbol list, ``ix_market_stock_daily_date_market``
        for the whole market) and by availability.
        """
        row = MarketStockDayRow
        statement = select(row.symbol, row.trading_date, row.name, row.close, row.change).where(
            *cls._tl_filters(start, as_of)
        )
        if symbols is not None:
            statement = statement.where(row.symbol.in_(symbols))
        return (
            statement.distinct(row.symbol, row.trading_date)
            .order_by(row.symbol, row.trading_date, row.available_at.desc(), row.source.desc())
            .subquery()
        )

    async def timeline_stock_prices(
        self, symbols: list[str], start: date, as_of: date
    ) -> dict[str, list[tuple[date, float, float]]]:
        """``{symbol: [(trading_date, close, change)]}`` oldest first, in ``[start, as_of]``,
        known by the end of ``as_of``."""
        wanted = sorted({s.upper() for s in symbols})
        if not wanted:
            return {}
        rows = self._tl_one_row_per_day(start, as_of, wanted)
        statement = select(
            rows.c.symbol, rows.c.trading_date, rows.c.close, rows.c.change
        ).order_by(rows.c.symbol, rows.c.trading_date)
        out: dict[str, list[tuple[date, float, float]]] = {}
        for symbol, day, close, change in (await self.session.execute(statement)).all():
            out.setdefault(symbol, []).append((day, close, change))
        return out

    async def timeline_market_mean(self, start: date, as_of: date) -> dict[date, float]:
        """Equal-weight mean daily return of every listed stock per session in
        ``[start, as_of]`` known by the end of ``as_of`` (one row per symbol and day)."""
        rows = self._tl_one_row_per_day(start, as_of, None)
        previous = rows.c.close - rows.c.change
        statement = (
            select(rows.c.trading_date, func.avg(rows.c.change / previous))
            .where(previous > 0, func.abs(rows.c.change) <= MARKET_MEAN_MAX_MOVE * previous)
            .group_by(rows.c.trading_date)
            .order_by(rows.c.trading_date)
        )
        return {
            day: float(mean)
            for day, mean in (await self.session.execute(statement)).all()
            if mean is not None
        }

    async def timeline_events(
        self,
        symbols: list[str] | None,
        since: datetime,
        as_of: datetime,
        *,
        material_only: bool = False,
    ) -> list[MarketEvent]:
        """Latest revision of each event announced in ``[since, as_of]`` and held by ``as_of``
        (plus ex-rights schedule rows still ahead of their date), for ``symbols`` or all.

        Same result as ``list_market_events``, but the time bound is applied before the
        revision ranking so only the window is ranked (``ix_market_events_announced`` for the
        whole market, ``ix_market_events_symbol_announced`` for symbols); ``announced_at``
        is carried unchanged across revisions, so the early filter drops no revision.
        ``material_only`` leaves out the ex-rights schedule rows (which have no time index),
        so the planner can use the announcement-time index alone.
        """
        if symbols is not None and not symbols:
            return []
        cls = MarketEventRow
        since_day = since.astimezone(_TL_TAIPEI).date()
        announced = (cls.kind != "ex_rights") & (cls.announced_at >= since) & (
            cls.announced_at <= as_of
        )
        wanted = (
            announced
            if material_only
            else announced | ((cls.kind == "ex_rights") & (cls.effective_date >= since_day))
        )
        rank = func.row_number().over(
            partition_by=[cls.symbol, cls.kind, cls.external_key],
            order_by=[cls.revision.desc()],
        )
        inner = select(cls, rank.label("rn")).where(cls.available_at <= as_of, wanted)
        if symbols is not None:
            inner = inner.where(cls.symbol.in_([s.upper() for s in symbols]))
        ranked = inner.subquery()
        row = aliased(cls, ranked)
        statement = (
            select(row).where(ranked.c.rn == 1).order_by(row.announced_at.desc(), row.symbol)
        )
        rows = (await self.session.execute(statement)).scalars().all()
        return [
            MarketEvent.model_validate({n: getattr(r, n) for n in MarketEvent.model_fields})
            for r in rows
        ]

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
