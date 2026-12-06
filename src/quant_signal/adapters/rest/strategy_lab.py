"""REST routes of the strategy lab (策略實驗室), installed with one line in ``main.py``.

Signed-in users only (API keys and anonymous callers get 403), the same rule as the paper
routes; every run is private to its owner. The model writes rules only; every number and
verdict comes from the fixed backtest. Nothing here places an order.

No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the repository
provider, a closure variable, when the route is defined.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from quant_signal.adapters.rest.security import Principal, enforce_quota, require_principal
from quant_signal.application.llm_analysis import create_llm_client
from quant_signal.application.strategy_lab import LabError, LabInvalid, StrategyLab
from quant_signal.domain.strategy_lab import (
    LabMeta,
    ManualRunRequest,
    ProposalRequest,
    StrategyRun,
    StrategyRunList,
)
from quant_signal.settings import get_settings


def _user_id(principal: Principal) -> UUID:
    if principal.kind != "user" or principal.user is None:
        raise HTTPException(
            status_code=403,
            detail="策略實驗室需要以 Google 帳號登入（API 金鑰與匿名存取不可使用）",
        )
    return principal.user.id


def install_strategy_lab(app: FastAPI, get_repository: Callable) -> None:
    @app.exception_handler(LabInvalid)
    async def _invalid(_: Request, exc: LabInvalid) -> JSONResponse:
        # the list of problems, one plain sentence each
        return JSONResponse(status_code=422, content={"detail": exc.errors})

    @app.exception_handler(LabError)
    async def _refused(_: Request, exc: LabError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    router = APIRouter(prefix="/api/v1/strategy-lab", dependencies=[Depends(require_principal)])
    User = Annotated[Principal, Depends(require_principal)]

    def _lab(repository, *, with_client: bool = False) -> StrategyLab:
        live = get_settings()
        enabled = not live.llm_errors()
        return StrategyLab(
            repository,
            client=create_llm_client(live) if with_client and enabled else None,
            llm_enabled=enabled,
        )

    async def lab(repository: Annotated[object, Depends(get_repository)]) -> StrategyLab:
        return _lab(repository)

    Lab = Annotated[StrategyLab, Depends(lab)]

    async def proposal_allowed(
        principal: User, repository: Annotated[object, Depends(get_repository)]
    ) -> None:
        """Runs before the quota dependency, so a refused request never uses a quota slot:
        signed in, model configured, stored history ready, under the run limits."""
        user_id = _user_id(principal)
        await _lab(repository).check_can_propose(user_id)

    @router.get("/meta", response_model=LabMeta)
    async def meta(principal: User, svc: Lab) -> LabMeta:
        _user_id(principal)
        return await svc.meta()

    @router.post(
        "/proposals",
        response_model=StrategyRun,
        dependencies=[Depends(proposal_allowed), Depends(enforce_quota("llm"))],
    )
    async def propose(
        body: ProposalRequest,
        principal: User,
        repository: Annotated[object, Depends(get_repository)],
    ) -> StrategyRun:
        """Ask the model for the rules of a strategy matching ``goal``; a valid proposal is
        queued for the fixed backtest, an invalid one (after one correction round) is stored
        as ``rejected`` with the reasons."""
        service = _lab(repository, with_client=True)
        try:
            return await service.propose(_user_id(principal), body.goal)
        except ValueError as exc:  # the provider's own message, written for the user
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            # Not str(exc): an HTTP error's text carries the model server's address.
            raise HTTPException(status_code=502, detail="AI 暫時沒有回應，請稍後再試") from exc

    @router.post("/runs", response_model=StrategyRun)
    async def submit(body: ManualRunRequest, principal: User, svc: Lab) -> StrategyRun:
        """Queue a strategy written by hand (no model call)."""
        return await svc.submit(_user_id(principal), body.spec)

    @router.get("/runs", response_model=StrategyRunList)
    async def runs(
        principal: User,
        svc: Lab,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> StrategyRunList:
        return await svc.list(_user_id(principal), limit=limit, offset=offset)

    @router.get("/runs/{run_id}", response_model=StrategyRun)
    async def run(run_id: UUID, principal: User, svc: Lab) -> StrategyRun:
        return await svc.get(_user_id(principal), run_id)

    app.include_router(router)
