from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from quant_signal.domain.etf import EtfDay
from quant_signal.domain.market_position import IndexReportRefused
from quant_signal.domain.models import Bar, CorporateAction, InstitutionalFlow, MarketStockDay
from quant_signal.infrastructure.providers.cache import (
    TAIPEI,
    CorporateActionReportStore,
    ReportCache,
    is_settled,
)
from quant_signal.infrastructure.providers.etf_quotes import parse_tpex_etfs
from quant_signal.infrastructure.providers.market_snapshot import (
    StockCredit,
    StockFlow,
    build_market_stock_days,
    to_int,
)
from quant_signal.infrastructure.providers.twse import (
    FlowSink,
    TwseDailyMarket,
    TwseSecurityQuote,
    _available_at,
    _integer,
    _is_common_stock,
    _month_starts,
    _number,
    _roc_date,
    corporate_action_windows,
)

TPEX_BASE_URL = "https://www.tpex.org.tw"
TPEX_SOURCE = "tpex_official"
# A cached index month that lacks a past date is refetched at most this often: the month
# table grows by one row per trading day, and a holiday must not cost a request per call.
INDEX_MONTH_REFRESH = timedelta(minutes=15)


def _signed_change(value: Any) -> float:
    try:
        return float(str(value).strip().replace(",", "").replace("+", ""))
    except ValueError:
        return 0.0


class TpexProvider:
    """Taipei Exchange official after-market data adapter."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        request_interval_seconds: float = 0.35,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(
            base_url=TPEX_BASE_URL,
            timeout=30,
            follow_redirects=True,
            headers={
                "Accept": "application/json",
                "User-Agent": "quant-signal-server/0.1 (+research; respectful-rate-limit)",
            },
        )
        self.request_interval_seconds = request_interval_seconds
        self.instrument_names: dict[str, str] = {}
        self._clock = clock or (lambda: datetime.now(UTC))
        # (window start, window end) -> raw exDailyQ payload of a finished year.
        self._corporate_action_payloads: dict[tuple[date, date], dict[str, Any]] = {}
        # Month start -> {trading date: index close}, and when that month was fetched.
        self._index_month_cache: dict[date, dict[date, float]] = {}
        self._index_month_fetched: dict[date, datetime] = {}
        self._report_cache = ReportCache()

    async def __aenter__(self) -> TpexProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    async def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(7):
            try:
                response = await self.client.get(path, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("TPEx returned a non-object response")
                await asyncio.sleep(self.request_interval_seconds)
                return payload
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                await asyncio.sleep(min(1.5 * (2**attempt), 15))
        raise RuntimeError(f"TPEx request failed after retries: {path}") from last_error

    async def _get_daily_report(
        self,
        path: str,
        params: dict[str, str],
        trading_date: date,
    ) -> dict[str, Any]:
        """Market-wide daily reports are identical for every symbol once settled."""
        if not is_settled(trading_date):
            return await self._get_json(path, params)
        cached = self._report_cache.get(path, params)
        if cached is not None:
            return cached
        payload = await self._get_json(path, params)
        self._report_cache.put(path, params, payload)
        return payload

    async def fetch_symbol_bars(
        self,
        symbol: str,
        *,
        start: date,
        end: date,
    ) -> list[Bar]:
        code = symbol.strip().upper().removesuffix(".TWO")
        if len(code) != 4 or not code.isdigit():
            raise ValueError("TPEx stock symbols must be four digits, e.g. 6488.TWO")
        bars: list[Bar] = []
        for month in _month_starts(start, end):
            payload = await self._get_json(
                "/www/zh-tw/afterTrading/tradingStock",
                {
                    "code": code,
                    "date": month.strftime("%Y/%m/%d"),
                    "response": "json",
                },
            )
            if str(payload.get("stat", "ok")).lower() != "ok":
                continue
            tables = payload.get("tables") or []
            if not tables:
                continue
            subtitle = str(tables[0].get("subtitle") or "")
            name_match = re.search(rf"\b{re.escape(code)}\s+(.+?)\s+\d+年", subtitle)
            if name_match:
                self.instrument_names[f"{code}.TWO"] = name_match.group(1).strip()
            bars.extend(self.parse_monthly_stock(payload, f"{code}.TWO"))
        return [bar for bar in bars if start <= bar.trading_date <= end]

    async def fetch_index_bars(self, *, start: date, end: date) -> list[Bar]:
        bars: list[Bar] = []
        for month in _month_starts(start, end):
            payload = await self._get_json(
                "/www/zh-tw/indexInfo/inx",
                {"date": month.strftime("%Y/%m/%d"), "response": "json"},
            )
            bars.extend(self.parse_monthly_index(payload))
        return [bar for bar in bars if start <= bar.trading_date <= end]

    async def fetch_index_closes(self, month: date) -> list[tuple[date, float]]:
        """TPEx index closes of one calendar month."""
        payload = await self._get_json(
            "/www/zh-tw/indexInfo/inx",
            {"date": month.replace(day=1).strftime("%Y/%m/%d"), "response": "json"},
        )
        return self.parse_index_closes(payload, month)

    @classmethod
    def parse_index_closes(
        cls, payload: dict[str, Any], month: date
    ) -> list[tuple[date, float]]:
        # A month without data (e.g. a future one) answers "ok" with an empty table.
        if str(payload.get("stat", "")).lower() != "ok" or not payload.get("tables"):
            raise IndexReportRefused(f"TPEx index {month:%Y-%m}: {payload.get('stat')!r}")
        bars = cls.parse_monthly_index(payload)
        if len(bars) != len(payload["tables"][0].get("data") or []):
            raise IndexReportRefused(f"TPEx index {month:%Y-%m}: unreadable rows")
        closes = [(bar.trading_date, bar.close) for bar in bars]
        if any((day.year, day.month) != (month.year, month.month) for day, _ in closes):
            raise IndexReportRefused(f"TPEx index {month:%Y-%m}: answered another month")
        return closes

    async def fetch_corporate_actions(
        self,
        symbol: str,
        *,
        start: date,
        end: date,
        store: CorporateActionReportStore | None = None,
    ) -> list[CorporateAction]:
        code = symbol.strip().upper().removesuffix(".TWO")
        today = self._clock().astimezone(TAIPEI).date()
        actions: list[CorporateAction] = []
        for window_start, window_end, immutable in corporate_action_windows(
            start, end, today
        ):
            key = (window_start, window_end)
            payload = self._corporate_action_payloads.get(key) if immutable else None
            if payload is None and immutable and store is not None:
                payload = await store.load_corporate_action_report(TPEX_SOURCE, window_start.year)
                if payload is not None:
                    self._corporate_action_payloads[key] = payload
            if payload is None:
                payload = await self._get_json(
                    "/www/zh-tw/bulletin/exDailyQ",
                    {
                        "startDate": window_start.strftime("%Y/%m/%d"),
                        "endDate": window_end.strftime("%Y/%m/%d"),
                        "response": "json",
                    },
                )
                # Only a good answer is kept: an error answer cached for a past year would
                # silently drop that year's events from every later adjustment.
                if (
                    immutable
                    and str(payload.get("stat", "")).lower() == "ok"
                    and payload.get("tables")
                ):
                    self._corporate_action_payloads[key] = payload
                    # An empty year is not persisted: every published year has events.
                    if store is not None and payload["tables"][0].get("data"):
                        await store.save_corporate_action_report(
                            TPEX_SOURCE, window_start.year, payload
                        )
            actions.extend(self.parse_corporate_actions(payload, f"{code}.TWO"))
        return [action for action in actions if start <= action.ex_date <= end]

    async def _daily_quotes_payload(self, trading_date: date) -> dict[str, Any]:
        return await self._get_json(
            "/www/zh-tw/afterTrading/dailyQuotes",
            {"date": trading_date.strftime("%Y/%m/%d"), "response": "json"},
        )

    async def fetch_market_quotes(self, trading_date: date) -> TwseDailyMarket | None:
        payload = await self._daily_quotes_payload(trading_date)
        index_close = await self._index_close(trading_date)
        if index_close is None:
            return None
        return self.parse_daily_market(payload, index_close=index_close)

    async def fetch_market_quotes_range(
        self,
        trading_dates: list[date],
        *,
        concurrency: int = 4,
    ) -> dict[date, TwseDailyMarket | None]:
        """Fetch independent daily quote reports concurrently with a small limit."""

        # Sequentially, so a stale month is refetched once rather than by every task.
        index_closes = {item: await self._index_close(item) for item in trading_dates}
        semaphore = asyncio.Semaphore(concurrency)

        async def fetch_one(trading_date: date) -> tuple[date, TwseDailyMarket | None]:
            async with semaphore:
                payload = await self._daily_quotes_payload(trading_date)
            index_close = index_closes[trading_date]
            if index_close is None:
                return trading_date, None
            return trading_date, self.parse_daily_market(
                payload,
                index_close=index_close,
            )

        return dict(await asyncio.gather(*(fetch_one(item) for item in trading_dates)))

    async def fetch_market_day(self, trading_date: date) -> TwseDailyMarket | None:
        parsed = await self.fetch_market_quotes(trading_date)
        if parsed is None:
            return None
        return await self.enrich_market_day(parsed)

    async def fetch_market_stock_day(self, trading_date: date) -> list[MarketStockDay]:
        """Every common OTC stock's quote, institutional flow and credit balance.

        Needs only the day's quotes: the index close is a market-observation figure, and a
        missing one must not erase every stock row of a trading day.
        """
        return (await self.fetch_market_day_rows(trading_date))[0]

    async def fetch_market_day_rows(
        self, trading_date: date, *, flow_sink: FlowSink | None = None
    ) -> tuple[list[MarketStockDay], list[EtfDay]]:
        """The day's stock rows and ETF rows from one dailyQuotes download.

        Each stock's gross institutional flows from the report fetched alongside go to
        ``flow_sink`` so a per-stock job never downloads the day again.
        """
        payload = await self._daily_quotes_payload(trading_date)
        etfs = self.parse_etf_day(payload, trading_date)
        parsed = self.parse_daily_quotes(payload)
        if parsed is None or parsed[0] != trading_date:
            return [], etfs
        requested = trading_date.strftime("%Y/%m/%d")
        flow_payload = await self._get_json(
            "/www/zh-tw/insti/dailyTrade",
            {"type": "Daily", "sect": "EW", "date": requested, "response": "json"},
        )
        credit_payload = await self._get_json(
            "/www/zh-tw/margin/balance",
            {"date": requested, "response": "json"},
        )
        if flow_sink is not None:
            if all_flows := self.parse_market_institutional_flows(flow_payload, trading_date):
                await flow_sink(all_flows)
        stocks = build_market_stock_days(
            parsed[1],
            market="TWO",
            source=TPEX_SOURCE,
            available_at=_available_at(trading_date),
            flows=self.parse_all_stock_flows(flow_payload),
            credit=self.parse_all_stock_credit(credit_payload),
            trading_date=trading_date,
        )
        return stocks, etfs

    async def fetch_market_etf_day(self, trading_date: date) -> list[EtfDay]:
        """ETF rows only: one dailyQuotes request, for a day whose stock rows are stored."""
        return self.parse_etf_day(await self._daily_quotes_payload(trading_date), trading_date)

    @staticmethod
    def parse_etf_day(payload: dict[str, Any], trading_date: date) -> list[EtfDay]:
        rows = parse_tpex_etfs(
            payload, available_at=_available_at(trading_date), source=TPEX_SOURCE
        )
        return [row for row in rows if row.trading_date == trading_date]

    @staticmethod
    def parse_all_stock_flows(payload: dict[str, Any]) -> dict[str, StockFlow]:
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        flows: dict[str, StockFlow] = {}
        for row in rows:
            try:
                flows[str(row[0]).strip()] = StockFlow(
                    foreign_net=to_int(row[4]),
                    trust_net=to_int(row[13]),
                    dealer_net=to_int(row[22]),
                    total_net=to_int(row[23]),
                )
            except (IndexError, TypeError, ValueError):
                continue
        return flows

    @staticmethod
    def parse_all_stock_credit(payload: dict[str, Any]) -> dict[str, StockCredit]:
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        credit: dict[str, StockCredit] = {}
        for row in rows:
            try:
                credit[str(row[0]).strip()] = StockCredit(
                    margin_balance=to_int(row[6]),
                    margin_change=to_int(row[6]) - to_int(row[2]),
                    short_balance=to_int(row[14]),
                    short_change=to_int(row[14]) - to_int(row[10]),
                )
            except (IndexError, TypeError, ValueError):
                continue
        return credit

    async def fetch_institutional_flow(
        self,
        symbol: str,
        trading_date: date,
    ) -> InstitutionalFlow | None:
        code = symbol.strip().upper().removesuffix(".TWO")
        payload = await self._institutional_payload(trading_date)
        return self.parse_stock_institutional_flow(
            payload,
            f"{code}.TWO",
            trading_date=trading_date,
        )

    async def fetch_institutional_flows(
        self,
        symbol: str,
        *,
        start: date,
        end: date,
        concurrency: int = 4,
        market_sink: FlowSink | None = None,
        skip_ratio_days: frozenset[date] = frozenset(),  # noqa: ARG002 - TPEx has no ratio
    ) -> list[InstitutionalFlow]:
        """``symbol``'s flows over ``start``..``end``, oldest first.

        The report covers the whole market: every stock's rows parsed from a download go to
        ``market_sink`` so the next stock does not download the same day again.
        """
        code = symbol.strip().upper().removesuffix(".TWO")
        days = [
            date.fromordinal(ordinal)
            for ordinal in range(start.toordinal(), end.toordinal() + 1)
            if date.fromordinal(ordinal).weekday() < 5
        ]
        own: list[InstitutionalFlow] = []
        for offset in range(0, len(days), max(concurrency, 1)):
            batch = days[offset : offset + max(concurrency, 1)]
            payloads = await asyncio.gather(
                *(self._institutional_payload(day) for day in batch)
            )
            for day, payload in zip(batch, payloads, strict=True):
                market = self.parse_market_institutional_flows(payload, day)
                if market_sink is not None and market:
                    await market_sink(market)
                mine = self.parse_stock_institutional_flow(
                    payload, f"{code}.TWO", trading_date=day
                )
                if mine is not None:
                    own.append(mine)
        return own

    async def _institutional_payload(self, trading_date: date) -> dict[str, Any]:
        return await self._get_daily_report(
            "/www/zh-tw/insti/dailyTrade",
            {
                "type": "Daily",
                "sect": "EW",
                "date": trading_date.strftime("%Y/%m/%d"),
                "response": "json",
            },
            trading_date,
        )

    async def enrich_market_day(self, parsed: TwseDailyMarket) -> TwseDailyMarket:
        requested = parsed.trading_date.strftime("%Y/%m/%d")
        flow_payload = await self._get_json(
            "/www/zh-tw/insti/summary",
            {
                "type": "Daily",
                "prod": "1",
                "date": requested,
                "response": "json",
            },
        )
        margin_payload = await self._get_json(
            "/www/zh-tw/margin/balance",
            {"date": requested, "response": "json"},
        )
        try:
            foreign, trust, dealer = self.parse_institutional_flows(flow_payload)
            margin, short = self.parse_margin_balances(margin_payload)
            complete = True
        except (KeyError, TypeError, ValueError):
            foreign = trust = dealer = margin = short = 0.0
            complete = False
        return TwseDailyMarket(
            trading_date=parsed.trading_date,
            index_close=parsed.index_close,
            quotes=parsed.quotes,
            turnover_value=parsed.turnover_value,
            foreign_net_flow=foreign,
            investment_trust_net_flow=trust,
            dealer_net_flow=dealer,
            margin_balance=margin,
            short_balance=short,
            capital_data_complete=complete,
        )

    def _index_month_may_grow(self, month: date, trading_date: date) -> bool:
        """Whether refetching ``month`` could now answer ``trading_date``.

        Not for a future date, nor for a month fetched after it ended (complete), nor
        within ``INDEX_MONTH_REFRESH`` of the last fetch (a holiday stays absent).
        """
        now = self._clock()
        if trading_date > now.astimezone(TAIPEI).date():
            return False
        fetched_at = self._index_month_fetched.get(month)
        if fetched_at is None:
            return True
        following = (month + timedelta(days=32)).replace(day=1)
        if fetched_at.astimezone(TAIPEI).date() >= following:
            return False
        return now - fetched_at >= INDEX_MONTH_REFRESH

    async def _index_close(self, trading_date: date) -> float | None:
        month = trading_date.replace(day=1)
        cached = self._index_month_cache.get(month)
        if cached is not None and trading_date in cached:
            return cached[trading_date]
        if cached is None or self._index_month_may_grow(month, trading_date):
            payload = await self._get_json(
                "/www/zh-tw/indexInfo/inx",
                {"date": month.strftime("%Y/%m/%d"), "response": "json"},
            )
            self._index_month_fetched[month] = self._clock()
            self._index_month_cache[month] = {
                bar.trading_date: bar.close for bar in self.parse_monthly_index(payload)
            }
        return self._index_month_cache[month].get(trading_date)

    @staticmethod
    def parse_monthly_stock(payload: dict[str, Any], symbol: str) -> list[Bar]:
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        result: list[Bar] = []
        for row in rows:
            try:
                trading_date = _roc_date(str(row[0]))
                result.append(
                    Bar(
                        symbol=symbol.upper(),
                        trading_date=trading_date,
                        open=_number(row[3]),
                        high=_number(row[4]),
                        low=_number(row[5]),
                        close=_number(row[6]),
                        volume=_integer(row[1]) * 1_000,
                        available_at=_available_at(trading_date),
                        source=TPEX_SOURCE,
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
        return result

    @staticmethod
    def parse_monthly_index(payload: dict[str, Any]) -> list[Bar]:
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        result: list[Bar] = []
        for row in rows:
            try:
                trading_date = date.fromisoformat(str(row[0]).replace("/", "-"))
                close = _number(row[4])
                result.append(
                    Bar(
                        symbol="^TWOII",
                        trading_date=trading_date,
                        open=_number(row[1]),
                        high=_number(row[2]),
                        low=_number(row[3]),
                        close=close,
                        adjusted_close=close,
                        volume=0,
                        available_at=_available_at(trading_date),
                        source=TPEX_SOURCE,
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
        return result

    @staticmethod
    def parse_corporate_actions(
        payload: dict[str, Any],
        symbol: str,
    ) -> list[CorporateAction]:
        code = symbol.upper().removesuffix(".TWO")
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        result: list[CorporateAction] = []
        for row in rows:
            try:
                if str(row[1]).strip() != code:
                    continue
                ex_date = _roc_date(str(row[0]))
                result.append(
                    CorporateAction(
                        symbol=f"{code}.TWO",
                        ex_date=ex_date,
                        previous_close=_number(row[3]),
                        reference_price=_number(row[4]),
                        event_type=str(row[8]).strip(),
                        available_at=_available_at(ex_date),
                        source=TPEX_SOURCE,
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
        return result

    @staticmethod
    def parse_daily_quotes(
        payload: dict[str, Any],
    ) -> tuple[date, tuple[TwseSecurityQuote, ...], float] | None:
        """``(reported date, common-stock quotes, their turnover)``; None without trades."""
        requested = str(payload.get("date") or "")
        if len(requested) != 8:
            return None
        trading_date = date.fromisoformat(f"{requested[:4]}-{requested[4:6]}-{requested[6:]}")
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        quotes: list[TwseSecurityQuote] = []
        turnover = 0.0
        for row in rows:
            try:
                code = str(row[0]).strip()
                if not _is_common_stock(code):
                    continue
                change = str(row[3]).strip()
                direction = 1 if change.startswith("+") else -1 if change.startswith("-") else 0
                value = _number(row[9])
                turnover += value
                quotes.append(
                    TwseSecurityQuote(
                        symbol=f"{code}.TWO",
                        name=str(row[1]).strip(),
                        trading_date=trading_date,
                        open=_number(row[4]),
                        high=_number(row[5]),
                        low=_number(row[6]),
                        close=_number(row[2]),
                        volume=_integer(row[8]),
                        turnover_value=value,
                        direction=direction,
                        change=_signed_change(row[3]),
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
        if not quotes or turnover <= 0:
            return None
        return trading_date, tuple(quotes), turnover

    @staticmethod
    def parse_daily_market(
        payload: dict[str, Any],
        *,
        index_close: float,
    ) -> TwseDailyMarket | None:
        parsed = TpexProvider.parse_daily_quotes(payload)
        if parsed is None:
            return None
        trading_date, quotes, turnover = parsed
        return TwseDailyMarket(
            trading_date=trading_date,
            index_close=index_close,
            quotes=quotes,
            turnover_value=turnover,
            foreign_net_flow=0,
            investment_trust_net_flow=0,
            dealer_net_flow=0,
            margin_balance=0,
            short_balance=0,
            capital_data_complete=False,
        )

    @staticmethod
    def parse_institutional_flows(
        payload: dict[str, Any],
    ) -> tuple[float, float, float]:
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        values: dict[str, float] = {}
        for row in rows:
            name = str(row[0]).strip()
            if "外資及陸資(不含自營商)" in name:
                values["foreign"] = _number(row[3])
            elif name == "投信":
                values["trust"] = _number(row[3])
            elif name == "自營商合計":
                values["dealer"] = _number(row[3])
        if values.keys() != {"foreign", "trust", "dealer"}:
            raise ValueError("TPEx institutional flow report fields changed")
        return values["foreign"], values["trust"], values["dealer"]

    @staticmethod
    def _flow_from_row(row: list[Any], code: str, trading_date: date) -> InstitutionalFlow:
        return InstitutionalFlow(
            symbol=f"{code}.TWO",
            trading_date=trading_date,
            foreign_buy=_integer(row[2]),
            foreign_sell=_integer(row[3]),
            foreign_net=_integer(row[4]),
            investment_trust_buy=_integer(row[11]),
            investment_trust_sell=_integer(row[12]),
            investment_trust_net=_integer(row[13]),
            dealer_buy=_integer(row[20]),
            dealer_sell=_integer(row[21]),
            dealer_net=_integer(row[22]),
            total_net=_integer(row[23]),
            available_at=_available_at(trading_date),
            source=TPEX_SOURCE,
        )

    @staticmethod
    def parse_stock_institutional_flow(
        payload: dict[str, Any],
        symbol: str,
        *,
        trading_date: date,
    ) -> InstitutionalFlow | None:
        code = symbol.upper().removesuffix(".TWO")
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        for row in rows:
            try:
                if str(row[0]).strip() != code:
                    continue
                return TpexProvider._flow_from_row(row, code, trading_date)
            except (IndexError, TypeError, ValueError):
                return None
        return None

    @staticmethod
    def parse_market_institutional_flows(
        payload: dict[str, Any], trading_date: date
    ) -> list[InstitutionalFlow]:
        """Every four-digit stock in the report (the rows ``parse_stock_...`` would build)."""
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables else []
        flows: list[InstitutionalFlow] = []
        for row in rows:
            try:
                code = str(row[0]).strip()
                if len(code) == 4 and code.isdigit():
                    flows.append(TpexProvider._flow_from_row(row, code, trading_date))
            except (IndexError, TypeError, ValueError):
                continue
        return flows

    @staticmethod
    def parse_margin_balances(payload: dict[str, Any]) -> tuple[float, float]:
        tables = payload.get("tables") or []
        summary = (tables[0].get("summary") or []) if tables else []
        if len(summary) < 2:
            raise ValueError("TPEx margin summary unavailable")
        margin = _number(summary[1][6]) * 1_000
        short = _number(summary[0][14])
        return margin, short
