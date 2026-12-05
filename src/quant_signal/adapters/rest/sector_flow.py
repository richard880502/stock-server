"""REST routes for the weekly sector money flow, installed with one line in ``main.py``.

No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the
repository provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.sector_flow import (
    DEFAULT_WEEKS,
    MAX_WEEKS,
    MIN_WEEKS,
    SectorFlowService,
)
from quant_signal.application.sector_flow_ports import SectorFlowRepository
from quant_signal.domain.sector_flow import SectorFlowDetail, SectorFlowOverview

Weeks = Annotated[
    int, Query(ge=MIN_WEEKS + 1, le=MAX_WEEKS, description="Number of ISO weeks, newest last")
]


def install_sector_flow(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/market/sector-flows", response_model=SectorFlowOverview)
    async def sector_flows(
        repository: Annotated[SectorFlowRepository, Depends(get_repository)],
        weeks: Weeks = DEFAULT_WEEKS,
        as_of: Annotated[date | None, Query()] = None,
    ) -> SectorFlowOverview:
        """Weekly net institutional buying, turnover share and return per industry group,
        with persistence measures and the inflow / outflow ranking."""
        return await SectorFlowService(repository).overview(weeks=weeks, as_of=as_of)

    @router.get("/market/sector-flows/{code}", response_model=SectorFlowDetail)
    async def sector_flow_detail(
        code: str,
        repository: Annotated[SectorFlowRepository, Depends(get_repository)],
        weeks: Weeks = DEFAULT_WEEKS,
        as_of: Annotated[date | None, Query()] = None,
    ) -> SectorFlowDetail:
        """One group's weekly series plus its top stocks by cumulative net buying."""
        result = await SectorFlowService(repository).detail(code, weeks=weeks, as_of=as_of)
        if result.group is None and result.weeks:
            raise HTTPException(status_code=404, detail="Unknown industry group")
        return result

    app.include_router(router)
