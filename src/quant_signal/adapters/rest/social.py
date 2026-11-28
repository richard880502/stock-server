"""REST routes for the crowd layer (群眾面), installed with one line in ``main.py``.

Aggregates only: no post title, author or text appears in any response. No
``from __future__ import annotations``: FastAPI must see the ``Depends`` of the repository
provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.ports import QuantRepository
from quant_signal.application.social_queries import MAX_HISTORY_DAYS, CrowdService
from quant_signal.domain.social import MarketCrowd, StockCrowd
from quant_signal.settings import get_settings


def install_social(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    def _service(repository) -> CrowdService:
        if not get_settings().social_ptt_enabled:
            raise HTTPException(status_code=404, detail="crowd layer is switched off")
        return CrowdService(repository)

    @router.get("/stocks/{symbol}/crowd", response_model=StockCrowd)
    async def stock_crowd(
        symbol: str,
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        days: Annotated[int, Query(ge=1, le=MAX_HISTORY_DAYS)] = 30,
    ) -> StockCrowd:
        """PTT Stock board attention and tone for one stock as known at the end of ``as_of``
        (Taipei). Attention and tone, not a trading signal."""
        service = _service(repository)
        return await service.stock(symbol, as_of=as_of or datetime.now(TAIPEI).date(), days=days)

    @router.get("/market/crowd", response_model=MarketCrowd)
    async def market_crowd(
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ) -> MarketCrowd:
        """The most discussed stocks and sudden jumps on the board, plus the reader's status."""
        service = _service(repository)
        return await service.market(as_of=as_of or datetime.now(TAIPEI).date(), limit=limit)

    app.include_router(router)
