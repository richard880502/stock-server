"""REST route for the market position (大盤位置), installed with one line in ``main.py``.

No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the
repository provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.index_ports import IndexCloseRepository
from quant_signal.application.market_position import MarketPositionService
from quant_signal.domain.market_position import IndexMarket, MarketPosition


def install_market_position(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/market-positions/{market}", response_model=MarketPosition)
    async def market_position(
        market: IndexMarket,
        repository: Annotated[IndexCloseRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
    ) -> MarketPosition:
        """The index against its one-year high, its 20/60/120-session averages and the
        running up or down phase."""
        return await MarketPositionService(repository).position(market, as_of=as_of or date.today())

    app.include_router(router)
