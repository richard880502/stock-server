"""REST route for the international linkage data (installed with one line in ``main.py``).

No ``from __future__ import annotations`` here: FastAPI must see the ``Depends`` of the
repository provider, which is a closure variable, when the route is defined.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.international_queries import InternationalService
from quant_signal.application.ports import QuantRepository
from quant_signal.domain.international import NIGHT_SERIES, InternationalLinkage
from quant_signal.settings import Settings, get_settings


def disabled_series(settings: Settings) -> set[str]:
    """Series whose source is switched off by configuration (for the response notice)."""
    if not settings.international_enabled:
        return {*NIGHT_SERIES, "usdtwd", "vix", "nasdaq100", "sp500"}
    flags = {
        **dict.fromkeys(NIGHT_SERIES, settings.international_night_enabled),
        "usdtwd": settings.international_fx_enabled,
        "vix": settings.international_vix_enabled,
        "nasdaq100": settings.international_fred_enabled,
        "sp500": settings.international_fred_enabled,
    }
    return {key for key, enabled in flags.items() if not enabled}


def install_international(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    @router.get("/market/international", response_model=InternationalLinkage)
    async def market_international(
        repository: Annotated[QuantRepository, Depends(get_repository)],
        as_of: Annotated[date | None, Query()] = None,
    ) -> InternationalLinkage:
        """Overnight context for Taiwan's open: TAIFEX night session, US closes, VIX and
        USD/TWD, each with the date it refers to, point-in-time as of ``as_of`` (default:
        today in Taipei, so the morning's data is not cut off by a UTC server clock)."""
        settings = get_settings()
        return await InternationalService(
            repository,
            disabled=disabled_series(settings),
            thin_below=settings.international_thin_volume,
        ).get(as_of=as_of or datetime.now(TAIPEI).date())

    app.include_router(router)
