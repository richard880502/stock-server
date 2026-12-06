"""REST route for the paper-account performance report, added to the paper router."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from quant_signal.application.paper_performance import PaperPerformance
from quant_signal.domain.paper_performance import PerformanceReport, PerformanceWindow


def install_paper_performance(router: APIRouter, user, service, user_id) -> None:
    """``user`` / ``service`` are the paper router's dependency annotations."""

    @router.get("/accounts/{account_id}/performance", response_model=PerformanceReport)
    async def performance(
        account_id: UUID,
        principal: user,
        svc: service,
        window: Annotated[PerformanceWindow, Query()] = "all",
    ):
        return await PaperPerformance(svc).report(user_id(principal), account_id, window)
