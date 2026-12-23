from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Cookie, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.application.auth import ApiKeyService
from quant_signal.application.ports import QuantRepository
from quant_signal.application.user_auth import (
    QUOTA_LABELS,
    SESSION_COOKIE,
    hash_token,
    quota_day,
    quota_limit,
    seconds_until_quota_reset,
    utcnow,
)
from quant_signal.domain.models import ApiKey, User
from quant_signal.infrastructure.db import PostgresQuantRepository, session_factory
from quant_signal.settings import get_settings


async def _get_repository() -> AsyncIterator[QuantRepository]:
    async with session_factory() as session:
        yield PostgresQuantRepository(session)


async def _unpin(repository: QuantRepository) -> None:
    """Hand the auth session's connection back to the pool once the lookup is done.

    A read leaves the session inside a transaction, which pins a pooled connection until
    the request ends. The route then opens its own session, so every signed-in request
    held one connection while waiting for a second: a burst as large as the pool (one
    dashboard page sends more requests than that) left each request waiting on the others
    until the pool timeout, 30 seconds later.
    """
    session = getattr(repository, "session", None)
    if isinstance(session, AsyncSession):
        await session.rollback()


def _extract_raw_key(
    authorization: str | None,
    x_api_key: str | None,
) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[len("bearer "):].strip()
    if x_api_key:
        return x_api_key.strip()
    return None


async def require_api_key(
    repository: Annotated[QuantRepository, Depends(_get_repository)],
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> ApiKey | None:
    settings = get_settings()
    if not settings.api_auth_enabled:
        return None
    raw_key = _extract_raw_key(authorization, x_api_key)
    if not raw_key:
        raise HTTPException(status_code=401, detail="missing API key")
    try:
        key = await ApiKeyService(repository).verify(raw_key)
    finally:
        await _unpin(repository)
    if key is None:
        raise HTTPException(status_code=401, detail="invalid or revoked API key")
    return key


@dataclass(frozen=True)
class Principal:
    """Who is calling: an API key (trusted tooling), a signed-in user, or nobody."""

    kind: Literal["anonymous", "api_key", "user"]
    user: User | None = None
    api_key: ApiKey | None = None


def advice_user_id(principal: Principal) -> UUID | None:
    """The signed-in user's id for an advice record; API keys and anonymous callers have none."""
    if principal.kind == "user" and principal.user is not None:
        return principal.user.id
    return None


async def require_principal(
    repository: Annotated[QuantRepository, Depends(_get_repository)],
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> Principal:
    settings = get_settings()
    raw_key = _extract_raw_key(authorization, x_api_key)
    try:
        if raw_key:
            key = await ApiKeyService(repository).verify(raw_key)
            if key is not None:
                return Principal("api_key", api_key=key)
            if settings.api_auth_enabled:
                raise HTTPException(status_code=401, detail="invalid or revoked API key")
        if session_token:
            user = await repository.get_user_by_session(hash_token(session_token), now=utcnow())
            if user is not None:
                return Principal("user", user=user)
    finally:
        await _unpin(repository)
    if settings.api_auth_enabled:
        raise HTTPException(status_code=401, detail="請先登入")
    return Principal("anonymous")


async def charge_quota(
    principal: Principal, repository: QuantRepository, action: str
) -> date | None:
    """Count one use of ``action`` for a signed-in user, raising 429 once today's limit is
    reached. Returns the day it was counted on (what a refund needs), None for API keys and
    anonymous callers, who are not limited."""
    if principal.kind != "user" or principal.user is None:
        return None
    now = utcnow()
    limit = quota_limit(get_settings(), action)
    day = quota_day(now)
    allowed, _ = await repository.consume_usage(principal.user.id, action, day, limit=limit)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"今日{QUOTA_LABELS[action]}次數已達上限（{limit} 次），請明天再試。",
            headers={"Retry-After": str(seconds_until_quota_reset(now))},
        )
    return day


def enforce_quota(action: str):
    """Per-user daily limit on an expensive endpoint; API keys and anonymous
    callers (auth disabled, e.g. local development) are not limited."""

    async def dependency(
        principal: Annotated[Principal, Depends(require_principal)],
        repository: Annotated[QuantRepository, Depends(_get_repository)],
    ) -> None:
        await charge_quota(principal, repository, action)

    return dependency
