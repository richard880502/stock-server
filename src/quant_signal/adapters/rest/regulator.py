"""REST routes of the regulator notices (主管機關公告), installed with one line in ``main.py``.

Read-only; display and counting only. No ``from __future__ import annotations``: FastAPI must
see the ``Depends`` of the repository provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.regulator_ports import RegulatorRepository
from quant_signal.application.regulator_queries import RegulatorService
from quant_signal.domain.regulator import Kind, RegulatorDailyCounts, RegulatorNoticePage


def install_regulator(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/regulator/notices", response_model=RegulatorNoticePage)
    async def regulator_notices(
        repository: Annotated[RegulatorRepository, Depends(get_repository)],
        kind: Annotated[Kind | None, Query()] = None,
        symbol: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        start: Annotated[date | None, Query()] = None,
        end: Annotated[date | None, Query()] = None,
        as_of: Annotated[date | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> RegulatorNoticePage:
        """Official notices of the Financial Supervisory Commission (新聞稿, 重要公告, 裁罰,
        法令函釋), newest first, each with a link to the original. ``symbol`` keeps the
        penalties whose title names that listed company; ``start`` / ``end`` bound the
        publication date. Display only: never part of a signal, a score or an AI prompt.
        Point-in-time as of ``as_of`` (default: today in Taipei)."""
        return await RegulatorService(repository).notices(
            as_of=as_of or datetime.now(TAIPEI).date(),
            kind=kind,
            symbol=symbol,
            start=start,
            end=end,
            limit=limit,
            offset=offset,
        )

    @router.get("/regulator/notices/daily", response_model=RegulatorDailyCounts)
    async def regulator_daily(
        repository: Annotated[RegulatorRepository, Depends(get_repository)],
        kind: Annotated[Kind | None, Query()] = None,
        start: Annotated[date | None, Query()] = None,
        end: Annotated[date | None, Query()] = None,
        as_of: Annotated[date | None, Query()] = None,
    ) -> RegulatorDailyCounts:
        """How many notices were published on each day, per kind (default: the last 30 days
        up to ``as_of``, at most 366). Point-in-time as of ``as_of``."""
        return await RegulatorService(repository).daily(
            as_of=as_of or datetime.now(TAIPEI).date(), start=start, end=end, kind=kind
        )

    app.include_router(router)
