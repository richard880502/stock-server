"""REST routes for the data-health page (資料健康狀態), installed with one line in ``main.py``.

Read-only and open to every signed-in user (there is no admin role in the app). The report is
computed from stored data only, always for the longest window (``MAX_DAYS``) in ONE cache entry
(shorter windows are slices of it); concurrent requests rebuild it once, and the answer is kept
for ``CACHE_SECONDS`` so the app header polling it costs the database next to nothing.
No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the
repository provider, a closure variable, when the route is defined.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from quant_signal.adapters.rest.security import require_principal
from quant_signal.application.data_health import (
    DEFAULT_DAYS,
    MAX_DAYS,
    DataHealthService,
    SourceCaps,
    taipei_day,
)
from quant_signal.application.data_health_catalogue import disabled_keys
from quant_signal.application.data_health_ports import HealthRepository
from quant_signal.application.result_cache import ResultCache
from quant_signal.domain.data_health import HealthReport, HealthStatus
from quant_signal.infrastructure.providers.shioaji_budget import KINDS, PREFIX, TICKS_SESSION_CAP
from quant_signal.settings import Settings, get_settings

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60.0
REDIS_TIMEOUT_SECONDS = 1.0
REPORT_KEY = "data-health"
_cache = ResultCache(max_entries=2, ttl_seconds=CACHE_SECONDS)


def clear_cache() -> None:
    _cache.clear()


def caps_from_settings(settings: Settings) -> SourceCaps:
    return SourceCaps(
        ptt_daily=settings.social_ptt_daily_budget,
        news_feeds_daily=settings.news_feed_requests_per_day,
        regulator_daily=settings.regulator_feed_requests_per_day,
        llm_per_user_daily=settings.quota_llm_per_day,
        shioaji_kbars_session=settings.quotes_backfill_intraday_max,
        shioaji_ticks_session=TICKS_SESSION_CAP,
    )


async def read_shioaji_usage(settings: Settings, today: date) -> dict[str, dict[date, int]] | None:
    """Today's and yesterday's query counters of the broker budget, or None when the quote
    collector is off or Redis does not answer (the counters live only there, for two days)."""
    if not settings.quotes_enabled:
        return None
    from redis.asyncio import Redis

    days = [today - timedelta(days=1), today]
    redis = None
    try:
        # Built inside the try: a malformed URL must cost the counters, not the endpoint.
        redis = Redis.from_url(
            settings.quotes_redis_url.get_secret_value(),
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
        )
        out: dict[str, dict[date, int]] = {}
        for kind in KINDS:
            if kind == "snapshots":
                continue
            values = await asyncio.wait_for(
                redis.mget([f"{PREFIX}{kind}:{day.isoformat()}" for day in days]),
                REDIS_TIMEOUT_SECONDS,
            )
            out[kind] = {day: int(value or 0) for day, value in zip(days, values, strict=True)}
        return out
    except Exception:
        logger.warning("broker budget counters unavailable for the data-health page")
        return None
    finally:
        if redis is not None:
            await redis.aclose()


def install_data_health(app, get_repository: Callable) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])

    async def _report(repository: HealthRepository, days: int) -> HealthReport:
        async def compute() -> HealthReport:
            settings = get_settings()
            now = datetime.now(UTC)
            service = DataHealthService(
                repository, caps_from_settings(settings), disabled_keys(settings)
            )
            return await service.report(
                now=now,
                days=MAX_DAYS,
                shioaji_usage=await read_shioaji_usage(settings, taipei_day(now)),
            )

        report = await _cache.get_or_compute(REPORT_KEY, compute)
        return report.last_days(days)

    @router.get("/data-health", response_model=HealthReport)
    async def data_health(
        repository: Annotated[HealthRepository, Depends(get_repository)],
        days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = DEFAULT_DAYS,
    ) -> HealthReport:
        """Per dataset per day what arrived (complete / partial / missing / not expected /
        pending), the current problems, and per external source the requests, caps and blocks."""
        return await _report(repository, days)

    @router.get("/data-health/status", response_model=HealthStatus)
    async def data_health_status(
        repository: Annotated[HealthRepository, Depends(get_repository)],
    ) -> HealthStatus:
        """Only the overall level (正常 / 留意 / 異常) and the problem list, for the app header."""
        report = await _report(repository, DEFAULT_DAYS)
        return HealthStatus(
            as_of=report.as_of,
            overall=report.overall,
            overall_label=report.overall_label,
            summary=report.summary,
            problem_count=len(report.problems),
            problems=report.problems[:8],
        )

    app.include_router(router)
