"""REST routes of the playbook (進出場建議): today, one stock, the rules, the public record,
holding marks and the optional debate. Installed with one line in ``main.py``.

Only ``POST .../debate`` can lead to a model call. No route logs a request body, so a cost
price stays between the caller and the holdings store.

No ``from __future__ import annotations``: FastAPI must see the ``Depends`` of the
repository provider, a closure variable, when the route is defined.
"""

import importlib
import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from quant_signal.adapters.rest.security import Principal, charge_quota, require_principal
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.playbook import PlaybookService
from quant_signal.application.playbook_ledger import MAX_RECORD_LIMIT, PlaybookLedger
from quant_signal.application.playbook_paper_report import PlaybookPaperReport
from quant_signal.application.playbook_ports import (
    DebateLimitReached,
    DebateService,
    DebateUnavailable,
)
from quant_signal.application.ports import QuantRepository
from quant_signal.application.result_cache import ResultCache
from quant_signal.application.stocks import StockNotFound, normalize_listed_symbol
from quant_signal.application.user_auth import seconds_until_quota_reset, utcnow
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.playbook import (
    Book,
    Holding,
    HoldingInput,
    HoldingItem,
    HoldingsResponse,
    PlaybookDebate,
    PlaybookToday,
    PlaybookVerdict,
    RecordResponse,
    RulesResponse,
    TradeState,
)
from quant_signal.domain.playbook_paper import PlaybookPaper
from quant_signal.settings import get_settings

DEBATE_MODULE = "quant_signal.application.playbook_debate"
DEBATE_CLOSED = "辯論功能尚未開放"
MAX_INT = 2**31 - 1  # Postgres INTEGER; a larger argument would fail in the query

# The summary values both accounts from their whole history; the home page asks for it too.
PAPER_CACHE_SECONDS = 60.0
_paper_cache = ResultCache(max_entries=2, ttl_seconds=PAPER_CACHE_SECONDS)

Symbol = Annotated[str, Path(min_length=1, max_length=32)]


def clear_paper_cache() -> None:
    _paper_cache.clear()


def _require_enabled() -> None:
    if not get_settings().playbook_enabled:
        raise HTTPException(status_code=503, detail="進出場建議功能目前關閉")


def _debate_service() -> DebateService:
    """Loaded only when the debate is switched on, so the server runs without the module."""
    if not get_settings().playbook_debate_enabled:
        raise HTTPException(status_code=503, detail=DEBATE_CLOSED)
    try:
        module = importlib.import_module(DEBATE_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name != DEBATE_MODULE:
            raise
        raise HTTPException(status_code=503, detail=DEBATE_CLOSED) from exc
    return module.create_debate_service()


async def _stop_debates() -> None:
    """End the running debates of this process, so each stores its failure and refunds. The
    module is looked up, not loaded: without it nothing can be running."""
    stop = getattr(sys.modules.get(DEBATE_MODULE), "stop_runs", None)
    if stop is not None:
        await stop()


def _google_user(principal: Principal) -> UUID:
    if principal.kind != "user" or principal.user is None:
        raise HTTPException(status_code=403, detail="請先以 Google 帳號登入才能追蹤持股")
    return principal.user.id


def _not_found(exc: StockNotFound) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc))


async def _symbol_or_raw(repository: QuantRepository, raw: str) -> str:
    """``2330`` -> ``2330.TW`` for a filter or a removal; what cannot be resolved (e.g. a
    delisted stock) is kept as typed."""
    try:
        return await normalize_listed_symbol(repository, raw, include_etf=True)
    except StockNotFound:
        return raw.strip().upper()


async def _listed_symbol(repository: QuantRepository, user_id: UUID, raw: str) -> str:
    """The symbol a holding may be stored under: a listed one, or one already marked (which
    may since have been suspended)."""
    symbol = await normalize_listed_symbol(repository, raw, include_etf=True)
    if await repository.get_playbook_holding(user_id, symbol) is not None:
        return symbol
    if is_etf_symbol(symbol):
        found = await repository.search_etf_instruments(symbol.split(".")[0], limit=20)
    else:
        found = await repository.search_market_stocks(symbol, limit=20)
    if all(item.symbol != symbol for item in found):
        raise StockNotFound(symbol)
    return symbol


def install_playbook(app, get_repository: Callable) -> None:
    old_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with old_lifespan(application):
            try:
                yield
            finally:
                await _stop_debates()

    app.router.lifespan_context = lifespan
    router = APIRouter(
        prefix="/api/v1/playbook",
        dependencies=[Depends(require_principal), Depends(_require_enabled)],
    )
    Repository = Annotated[QuantRepository, Depends(get_repository)]
    Caller = Annotated[Principal, Depends(require_principal)]

    @router.get("/today", response_model=PlaybookToday)
    async def today(repository: Repository) -> PlaybookToday:
        """The stored conclusions of the newest day; nothing is computed here."""
        return await PlaybookService(repository).today()

    @router.get("/stocks/{symbol}", response_model=PlaybookVerdict)
    async def stock(symbol: Symbol, principal: Caller, repository: Repository) -> PlaybookVerdict:
        """The rule verdict on one stock; a signed-in user also gets their holding's."""
        user_id = principal.user.id if principal.user is not None else None
        try:
            return await PlaybookService(repository).for_symbol(symbol, user_id=user_id)
        except StockNotFound as exc:
            raise _not_found(exc) from exc

    @router.get("/rules", response_model=RulesResponse)
    async def rulebooks(repository: Repository) -> RulesResponse:
        return await PlaybookService(repository).rules()

    @router.get("/record", response_model=RecordResponse)
    async def record(
        repository: Repository,
        rulebook: Annotated[str | None, Query(max_length=64)] = None,
        version: Annotated[int | None, Query(ge=1, le=MAX_INT)] = None,
        setup: Annotated[str | None, Query(max_length=64)] = None,
        state: TradeState | None = None,
        book: Book | None = None,
        symbol: Annotated[str | None, Query(max_length=32)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_RECORD_LIMIT)] = 50,
        offset: Annotated[int, Query(ge=0, le=MAX_INT)] = 0,
    ) -> RecordResponse:
        """Every recorded trade, wins, losses and unfilled alike."""
        if symbol:
            symbol = await _symbol_or_raw(repository, symbol)
        return await PlaybookLedger(repository).record(
            rulebook_id=rulebook,
            version=version,
            setup=setup,
            state=state,
            book=book,
            symbol=symbol or None,
            limit=limit,
            offset=offset,
        )

    @router.get("/paper", response_model=PlaybookPaper)
    async def paper(repository: Repository) -> PlaybookPaper:
        """How the 規則追蹤帳戶 are doing; totals only, the details are under /paper."""
        settings = get_settings()
        switches = (settings.playbook_paper_enabled, settings.paper_trading_enabled)
        return await _paper_cache.get_or_compute(
            switches, PlaybookPaperReport(repository, settings).report
        )

    @router.get("/holdings", response_model=HoldingsResponse)
    async def holdings(principal: Caller, repository: Repository) -> HoldingsResponse:
        return await PlaybookService(repository).holdings(_google_user(principal))

    @router.put("/holdings/{symbol}", response_model=HoldingItem)
    async def save_holding(
        symbol: Symbol, body: HoldingInput, principal: Caller, repository: Repository
    ) -> HoldingItem:
        user_id = _google_user(principal)
        now = utcnow()
        if body.entry_date > now.astimezone(TAIPEI).date():
            raise HTTPException(status_code=422, detail="買進日不能晚於今天")
        try:
            symbol = await _listed_symbol(repository, user_id, symbol)
        except StockNotFound as exc:
            raise _not_found(exc) from exc
        held = {item.symbol for item in await repository.list_playbook_holdings(user_id)}
        limit = get_settings().playbook_max_holdings
        if symbol not in held and len(held) >= limit:
            raise HTTPException(
                status_code=409, detail=f"最多標記 {limit} 檔持股，請先移除已賣出的再新增"
            )
        holding = Holding(
            user_id=user_id,
            symbol=symbol,
            entry_date=body.entry_date,
            cost_price=body.cost_price,
            updated_at=now,
        )
        await repository.save_playbook_holding(holding)
        return await PlaybookService(repository).holding_item(holding)

    @router.delete("/holdings/{symbol}", status_code=204)
    async def delete_holding(symbol: Symbol, principal: Caller, repository: Repository) -> None:
        """Sold; removing a mark that is not there is not an error."""
        user_id = _google_user(principal)
        await repository.delete_playbook_holding(
            user_id, await _symbol_or_raw(repository, symbol)
        )

    @router.get("/stocks/{symbol}/debate", response_model=PlaybookDebate)
    async def debate(symbol: Symbol, repository: Repository) -> PlaybookDebate:
        service = _debate_service()
        try:
            found = await service.latest(repository, symbol)
        except StockNotFound as exc:
            raise _not_found(exc) from exc
        if found is None:
            raise HTTPException(status_code=404, detail="這檔還沒有辯論結果")
        return found

    @router.post("/stocks/{symbol}/debate", response_model=PlaybookDebate)
    async def start_debate(
        symbol: Symbol, response: Response, principal: Caller, repository: Repository
    ) -> PlaybookDebate:
        """200 with a finished debate, 202 while one is running. The daily ``llm`` quota is
        charged only when this call starts a run, and given back if the run fails."""
        service = _debate_service()
        charged: date | None = None

        async def charge() -> None:
            nonlocal charged
            errors = get_settings().llm_errors()
            if errors:
                raise HTTPException(
                    status_code=503, detail=f"LLM is not configured: {', '.join(errors)}"
                )
            if charged is None:
                charged = await charge_quota(principal, repository, "llm")

        async def refund() -> None:
            nonlocal charged
            day, charged = charged, None
            if day is None or principal.user is None:
                return
            # A session of its own: the run may fail long after this request has ended.
            provider = app.dependency_overrides.get(get_repository, get_repository)
            try:
                async with asynccontextmanager(provider)() as own:
                    await own.refund_usage(principal.user.id, "llm", day)
            except Exception:
                charged = day  # not given back: the next call tries again
                raise

        try:
            found = await service.start(repository, symbol, charge=charge, refund=refund)
        except StockNotFound as exc:
            await refund()
            raise _not_found(exc) from exc
        except DebateUnavailable as exc:
            await refund()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DebateLimitReached as exc:
            await refund()
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(seconds_until_quota_reset(utcnow()))},
            ) from exc
        except Exception:
            await refund()
            raise
        if found.status == "running":
            response.status_code = 202
        return found

    app.include_router(router)
