"""REST routes of the media layer (installed with one line in ``main.py``).

No ``from __future__ import annotations`` here: FastAPI must see the ``Depends`` of the
repository provider, which is a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.news_media_queries import MediaService
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.media import MarketMedia, StockMedia


def install_media(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/stocks/{symbol}/media", response_model=StockMedia)
    async def stock_media(
        symbol: str,
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        days: Annotated[int, Query(ge=1, le=90)] = 30,
    ) -> StockMedia:
        """Media attention and tone for one stock: how many headlines today and this week
        against its own trailing 20 trading days, the balance of classified headlines (hidden
        under 5), the newest headlines and how the stock is covered. Attention and tone only,
        not a trading signal. Point-in-time as of ``as_of`` (default: today in Taipei)."""
        if not symbol.strip() or len(symbol) > 32:
            raise HTTPException(status_code=404, detail="unknown symbol")
        return await MediaService(repository).stock(
            symbol, as_of=as_of or datetime.now(TAIPEI).date(), days=days
        )

    @router.get("/market/media", response_model=MarketMedia)
    async def market_media(
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ) -> MarketMedia:
        """Most-covered, most bullish-toned and most bearish-toned stocks of the day and the
        health of each news feed (tone lists need at least 5 classified headlines)."""
        return await MediaService(repository).market(
            as_of=as_of or datetime.now(TAIPEI).date(), limit=limit
        )

    app.include_router(router)
