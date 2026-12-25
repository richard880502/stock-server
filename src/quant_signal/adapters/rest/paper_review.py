"""REST route for the daily holdings review (每日持股檢視), added to the paper router.

Readable by whoever may read the account. Read only: it never places or changes an order.
"""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from quant_signal.application.paper_review import PaperReviewService
from quant_signal.domain.paper_review import HoldingsReview


def install_paper_review(router: APIRouter, user, service, user_id) -> None:
    """``user`` / ``service`` are the paper router's dependency annotations."""

    @router.get("/accounts/{account_id}/review", response_model=HoldingsReview)
    async def holdings_review(
        account_id: UUID,
        principal: user,
        svc: service,
        as_of: Annotated[date | None, Query()] = None,
    ):
        return await PaperReviewService(
            svc.repo, clock=svc.clock, site_accounts=svc.site_accounts
        ).review(user_id(principal), account_id, as_of)
