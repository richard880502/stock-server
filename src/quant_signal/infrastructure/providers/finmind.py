"""TXO institutional option positions from FinMind, a republication of the TAIFEX figures.

Used only where the official downloads (``taifex.py``) do not reach: they keep about six
months and may refuse automated clients. The open endpoint needs no key. One row per date,
買權/賣權 and investor class; amounts are thousands of NT$, and ``long``/``short`` are the
buy/sell sides of the official report, so the values map one to one.

The parser is pure (text in, typed rows out) and raises ``ValueError`` on a payload that is
not the expected one.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx

from quant_signal.domain.derivatives import OptionsInstitutionalDay
from quant_signal.infrastructure.providers.taifex import INVESTORS, available_at

FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
DATASET = "TaiwanOptionInstitutionalInvestors"
OPTION_ID = "TXO"
SOURCE = "finmind"
CALL_PUT = {"買權": "CALL", "賣權": "PUT"}
# OptionsInstitutionalDay field -> FinMind field.
FIELDS = {
    "buy_trade_contracts": "long_deal_volume",
    "buy_trade_value_ntd_k": "long_deal_amount",
    "sell_trade_contracts": "short_deal_volume",
    "sell_trade_value_ntd_k": "short_deal_amount",
    "buy_oi_contracts": "long_open_interest_balance_volume",
    "buy_oi_value_ntd_k": "long_open_interest_balance_amount",
    "sell_oi_contracts": "short_open_interest_balance_volume",
    "sell_oi_value_ntd_k": "short_open_interest_balance_amount",
}


def _row(item: object) -> OptionsInstitutionalDay | None:
    if not isinstance(item, dict):
        raise ValueError("unexpected FinMind row")
    if item.get("option_id") != OPTION_ID:
        return None
    try:
        day = date.fromisoformat(item["date"])
        side = CALL_PUT[item["call_put"]]
        investor = INVESTORS[item["institutional_investors"]]
        values = {name: item[source] for name, source in FIELDS.items()}
    except (KeyError, TypeError) as exc:
        raise ValueError(f"unexpected FinMind row: {exc!r}") from exc
    if any(type(value) is not int for value in values.values()):
        raise ValueError(f"unexpected FinMind figure on {day}")
    return OptionsInstitutionalDay(
        trading_date=day,
        contract=OPTION_ID,
        call_put=side,  # type: ignore[arg-type]
        investor=investor,  # type: ignore[arg-type]
        source=SOURCE,
        available_at=available_at(day),
        **values,
    )


def parse_options_institutional(text: str) -> list[OptionsInstitutionalDay]:
    """TXO rows of one API answer. An empty ``data`` list is a valid answer."""
    payload = json.loads(text)  # JSONDecodeError is a ValueError
    if not isinstance(payload, dict) or payload.get("msg") != "success":
        message = payload.get("msg") if isinstance(payload, dict) else None
        raise ValueError(f"FinMind did not answer success: {str(message)[:200]!r}")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("FinMind answer has no data list")
    return [row for row in map(_row, data) if row is not None]


REQUEST_TIMEOUT_SECONDS = 45.0


class FinMindUnavailable(RuntimeError):
    """Non-200 (including the rate limit) or no answer: stop asking for this tick."""


class FinMindClient:
    """Shared, throttled client for the open FinMind API (one instance per worker)."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        request_interval_seconds: float = 3.0,
    ) -> None:
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=60,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "User-Agent": "quant-signal-server/0.1 (+research; respectful-rate-limit)",
            },
        )
        self.request_interval_seconds = request_interval_seconds
        self._last_request: float | None = None

    async def __aenter__(self) -> FinMindClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    async def _wait_turn(self) -> None:
        loop = asyncio.get_running_loop()
        if self._last_request is not None:
            wait = self._last_request + self.request_interval_seconds - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
        self._last_request = loop.time()

    async def fetch_options_institutional(self, start: date, end: date) -> str:
        """The raw answer for ``[start, end]``; see ``parse_options_institutional``."""
        await self._wait_turn()
        params = {
            "dataset": DATASET,
            "data_id": OPTION_ID,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        try:
            # httpx times each phase separately; this bounds the whole request so a
            # trickling answer cannot eat the worker's budget for the feed.
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                response = await self.client.get(FINMIND_URL, params=params)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise FinMindUnavailable(f"FinMind request failed: {exc!r}") from exc
        if response.status_code != 200:
            raise FinMindUnavailable(f"FinMind answered {response.status_code}")
        return response.text
