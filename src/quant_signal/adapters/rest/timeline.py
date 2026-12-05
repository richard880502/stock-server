"""REST routes of the announcement-and-coverage timeline (installed with one line in ``main.py``).

No ``from __future__ import annotations`` here: FastAPI must see the ``Depends`` of the
repository provider, which is a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.ports import QuantRepository
from quant_signal.application.stocks import StockNotFound
from quant_signal.application.timeline import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    MAX_DAYS,
    MAX_LIMIT,
    MAX_MARKET_DAYS,
    MIN_LEAD_HOURS,
    TimelineService,
)
from quant_signal.domain.timeline import MediaFirstList, StockTimeline


def install_timeline(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/stocks/{symbol}/timeline", response_model=StockTimeline)
    async def stock_timeline(
        symbol: str,
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = DEFAULT_DAYS,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
        scope: Annotated[Literal["all", "official"], Query()] = "all",
    ) -> StockTimeline:
        """One stock's official announcements and media reports on one time line, newest
        first: reports about the same thing grouped under the announcement with the lead
        or lag in hours, the trading session of each item and the price around it, plus a
        per-company summary. ``scope=official`` keeps only the groups that have an
        announcement (media reports that match none are left out). Display and measurement
        only; point-in-time as of ``as_of``."""
        try:
            return await TimelineService(repository).stock(
                symbol,
                as_of=as_of or datetime.now(TAIPEI).date(),
                days=days,
                limit=limit,
                scope=scope,
            )
        except StockNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/market/timeline/media-first", response_model=MediaFirstList)
    async def media_first(
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        days: Annotated[int, Query(ge=1, le=MAX_MARKET_DAYS)] = 30,
        min_hours: Annotated[float, Query(ge=1, le=72)] = MIN_LEAD_HOURS,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
    ) -> MediaFirstList:
        """Recent announcements whose first linked media report came out more than
        ``min_hours`` earlier (default one day), newest announcement first, with the price
        move between the report and the announcement. Paginated and read only."""
        return await TimelineService(repository).media_first(
            as_of=as_of or datetime.now(TAIPEI).date(),
            days=days,
            min_hours=min_hours,
            limit=limit,
            offset=offset,
        )

    app.include_router(router)
