"""REST routes for the AI scorecard (AI 成績單), installed with one line in ``main.py``.

Every response is built from the models in ``domain/advice.py``, which carry no user id.
No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the
repository provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator

from quant_signal.adapters.rest.security import Principal, advice_user_id, require_principal
from quant_signal.application.advice_ports import AdviceRepository
from quant_signal.application.advice_review import AdviceReviewService
from quant_signal.application.data_sync import TAIPEI
from quant_signal.domain.advice import (
    HORIZONS,
    ReviewRecordDetail,
    ReviewRecordPage,
    ReviewSummary,
)

Kind = Literal["guide", "debate", "proposal"]


def _known_horizon(value: int) -> int:
    if value not in HORIZONS:
        raise ValueError(f"horizon must be one of {', '.join(str(h) for h in HORIZONS)}")
    return value


Horizon = Annotated[int, AfterValidator(_known_horizon)]


def install_advice_review(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/ai-review/summary", response_model=ReviewSummary)
    async def review_summary(
        repository: Annotated[AdviceRepository, Depends(get_repository)],
        horizon: Annotated[Horizon, Query()] = 20,
        days: Annotated[int, Query(ge=1, le=730)] = 180,
        kind: Annotated[Kind | None, Query()] = None,
    ) -> ReviewSummary:
        """Hit rate and average return of AI advice over the next ``horizon`` sessions,
        against the quant signal scored on the same samples."""
        return await AdviceReviewService(repository).summary(
            horizon=horizon, days=days, kind=kind, today=datetime.now(TAIPEI).date()
        )

    @router.get("/ai-review/records", response_model=ReviewRecordPage)
    async def review_records(
        repository: Annotated[AdviceRepository, Depends(get_repository)],
        principal: Annotated[Principal, Depends(require_principal)],
        kind: Annotated[Kind | None, Query()] = None,
        symbol: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ReviewRecordPage:
        """Stored advice, newest first, each with its measured outcomes. Proposals are
        listed only for the signed-in user who received them."""
        return await AdviceReviewService(repository).records(
            kind=kind,
            symbol=symbol,
            limit=limit,
            offset=offset,
            viewer_id=advice_user_id(principal),
        )

    @router.get("/ai-review/records/{advice_id}", response_model=ReviewRecordDetail)
    async def review_record(
        advice_id: UUID,
        repository: Annotated[AdviceRepository, Depends(get_repository)],
        principal: Annotated[Principal, Depends(require_principal)],
    ) -> ReviewRecordDetail:
        """One record with its evidence; someone else's proposal answers 404 like a
        missing record."""
        detail = await AdviceReviewService(repository).detail(
            advice_id, viewer_id=advice_user_id(principal)
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="advice record not found")
        return detail

    app.include_router(router)
