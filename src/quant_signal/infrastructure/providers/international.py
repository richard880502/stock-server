"""International linkage sources: fetching and pure parsers.

Every endpoint below was requested live on 2026-11-28 (a handful of polite requests, at
least a second apart); none needs a key or cookie. What was *rejected* after testing is as
important as what is used:

- **Night sessions** - TAIFEX ``/cht/3/futDataDown`` with ``commodity_id=all`` (the same
  download ``taifex.py`` uses; ~176 KB per day) carries TX plus the US-index futures UNF
  (Nasdaq-100), SPF (S&P 500), UDF (Dow), SOF (SOX) and CDF (TSMC): all published right after
  05:00, i.e. before Taiwan's open. Rows carry 交易時段 一般 / 盤後. A 盤後 row dated D is the
  night session that *ended at 05:00 on the calendar day after the previous trading day*
  (the Friday night session is booked under Monday); its 漲跌價 is measured from the
  previous day session's 結算價. At most a 28-day span per request (a ~120-day query
  answers with an HTML page). Quirks are those of ``taifex.py``: MS950 CSV, trailing spaces
  in the month, ``-`` for no trade, HTML on refusal.
- **USD/TWD** - TAIFEX OpenAPI ``/v1/DailyForeignExchangeRates`` (JSON, ~8 KB, the last ~40
  trading days: ``{"Date": "20261127", "USD/NTD": "32.935", ...}``). It is TAIFEX's own
  end-of-day reference rate used for margining, *not* the central bank's closing rate (the
  page says so). The CBC open-data API (``cpx.cbc.gov.tw`` BP01D01, 16:00 Taipei interbank
  rate) was tested and rejected: the file ends a month behind. The Bank of Taiwan board-rate
  CSV answers a bot-challenge page, which must not be bypassed.
- **VIX** - Cboe's own ``VIX_History.csv`` (``cdn-api.cboe.com``; the old ``cdn.cboe.com``
  host answers a 307 to it). Daily OHLC, ``MM/DD/YYYY``; Last-Modified on 2026-11-28 02:11
  GMT for the 2026-11-27 session (~8 h after that half-day's close).
- **Nasdaq-100 and S&P 500** - FRED ``fredgraph.csv?id=NASDAQ100|SP500&cosd=YYYY-MM-DD``
  (CSV, ``observation_date`` + series; empty value on US holidays). Measured publication:
  NASDAQ100 for the 2026-11-27 session was modified 2026-11-28 04:38 GMT (~10.6 h after the
  close, i.e. 12:38 Taipei, *after* Taiwan's open); SP500 had not appeared 21 h after the
  close. So FRED is "the last US close" for the Taipei day, not a pre-open source.
- Rejected: Stooq (a proof-of-work bot challenge on every CSV request), Cboe delayed-quote
  JSON and the Bank of Taiwan CSV (Cloudflare / bot challenges), Nasdaq Indexes' history page
  (anti-forgery cookie flow), Yahoo (unofficial), the FRED ``DEXTAUS`` series (weekly H.10
  release, a week behind). **SOX (費城半導體) and TSM ADR have no clean key-less source** and
  are therefore not collected.

Parsers are pure (text in, typed rows out), take a ``publication`` callable that returns the
moment a row for a trade date can be known, and raise ``ValueError`` when the header is not
the expected one (a block or error page).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import httpx

from quant_signal.domain.international import InternationalPoint
from quant_signal.infrastructure.providers import taifex as tx

TAIFEX_NIGHT_URL = tx.FUT_DAILY_URL
TAIFEX_FX_URL = f"{tx.OPENAPI_BASE}/DailyForeignExchangeRates"
CBOE_VIX_URL = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

SOURCE_TAIFEX = "taifex"
SOURCE_CBOE = "cboe"
SOURCE_FRED = "fred"

# Longest span one TX download may cover (verified: 28 days answers, ~120 days is refused).
NIGHT_CHUNK_DAYS = 28
FRED_SERIES = {"nasdaq100": "NASDAQ100", "sp500": "SP500"}

Publication = Callable[[date], datetime]


def night_form(start: date, end: date) -> dict[str, str]:
    """All futures products: one download carries TX and the US-index / TSMC futures."""
    return tx.range_form(start, end, down_type="1", commodity_id="all")


def fred_url(series: str, start: date) -> str:
    return f"{FRED_URL}?id={FRED_SERIES[series]}&cosd={start.isoformat()}"


def _dec(cell: str) -> Decimal | None:
    text = cell.strip().replace(",", "")
    if not text or text in {"-", "--", ".", "NaN", "nan", "N/D", "NULL"}:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


# --- Night sessions (TX and the TAIFEX-listed US-index / TSMC futures) ------------------------

# TAIFEX product code -> series. UNF 美國那斯達克100期貨, SPF 美國標普500期貨, UDF 美國道瓊期貨,
# SOF 美國費城半導體期貨, CDF 台積電期貨 (a 2,000-share stock future).
NIGHT_PRODUCTS = {
    "TX": "tx_night",
    "CDF": "tsmc_night",
    "SOF": "sox_night",
    "UNF": "ndx_night",
    "SPF": "spx_night",
    "UDF": "dji_night",
}


def parse_night_sessions(text: str, publication: Publication) -> list[InternationalPoint]:
    """One row per product and trading date: the front month's after-hours (盤後) session.

    Front month = the earliest *plain* delivery month (``YYYYMM``; spreads ``a/b`` are
    ignored) that has any row for that product on that date. A contract disappears from the
    file the day after it expires, so the roll happens by itself, and a front month whose
    night session did not trade (``-``) yields **no point** - the series never falls back to
    the next month, so a close and its reference always belong to the same contract.
    The reference price is ``close - 漲跌價`` (the previous day session's 結算價).
    """
    front: dict[tuple[date, str], str] = {}
    nights: dict[tuple[date, str, str], list[str]] = {}
    for row in tx._rows(text, required=("到期月份", "交易時段", "漲跌價")):
        if len(row) < 18:
            continue
        code, month, day = row[1].strip(), row[2].strip(), tx._day(row[0])
        if code not in NIGHT_PRODUCTS or day is None or not re.fullmatch(r"\d{6}", month):
            continue
        key = (day, code)
        front[key] = min(front.get(key, month), month)
        if row[17].strip() == "盤後":
            nights[(day, code, month)] = row
    out: list[InternationalPoint] = []
    for (day, code), month in sorted(front.items()):
        row = nights.get((day, code, month))
        close = _dec(row[6]) if row else None
        if row is None or close is None:
            continue
        change = _dec(row[7])
        out.append(
            InternationalPoint(
                series=NIGHT_PRODUCTS[code],
                trade_date=day,
                close=close,
                open=_dec(row[3]),
                high=_dec(row[4]),
                low=_dec(row[5]),
                reference_price=close - change if change is not None else None,
                contract=month,
                volume=tx._int(row[9]),
                source=SOURCE_TAIFEX,
                available_at=publication(day),
            )
        )
    return out


def parse_tx_night(text: str, publication: Publication) -> list[InternationalPoint]:
    """Only the TX rows of :func:`parse_night_sessions`."""
    return [p for p in parse_night_sessions(text, publication) if p.series == "tx_night"]


# --- USD/TWD ------------------------------------------------------------------------------


def parse_taifex_fx(text: str, publication: Publication) -> list[InternationalPoint]:
    """USD/NTD of TAIFEX's 每日外幣參考匯率 (OpenAPI JSON); rows without a rate are skipped."""
    try:
        items = json.loads(text)
    except ValueError as exc:
        raise ValueError("TAIFEX FX answer is not JSON") from exc
    if not isinstance(items, list):
        raise ValueError("unexpected TAIFEX FX payload")
    out: dict[date, InternationalPoint] = {}
    for item in items:
        if not isinstance(item, dict) or "USD/NTD" not in item:
            continue
        day = tx._day(str(item.get("Date", "")))
        rate = _dec(str(item["USD/NTD"]))
        if day is None or rate is None or rate <= 0:
            continue
        out[day] = InternationalPoint(
            series="usdtwd",
            trade_date=day,
            close=rate,
            source=SOURCE_TAIFEX,
            available_at=publication(day),
        )
    if items and not out and not any("USD/NTD" in i for i in items if isinstance(i, dict)):
        raise ValueError("TAIFEX FX payload has no USD/NTD column")
    return sorted(out.values(), key=lambda p: p.trade_date)


# --- US closes ----------------------------------------------------------------------------


def parse_fred_csv(text: str, series: str, publication: Publication) -> list[InternationalPoint]:
    """FRED ``fredgraph.csv``: ``observation_date,<ID>``; empty or ``.`` values are holidays."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    expected = FRED_SERIES[series]
    if (
        not rows
        or len(rows[0]) < 2
        or rows[0][0].strip() not in {"observation_date", "DATE"}
        or rows[0][1].strip() != expected
    ):
        raise ValueError(f"unexpected FRED header for {expected}: {rows[0][:2] if rows else []}")
    out: list[InternationalPoint] = []
    for row in rows[1:]:
        if len(row) < 2:
            continue
        try:
            day = date.fromisoformat(row[0].strip())
        except ValueError:
            continue
        value = _dec(row[1])
        if value is None or value <= 0:
            continue
        out.append(
            InternationalPoint(
                series=series,
                trade_date=day,
                close=value,
                source=SOURCE_FRED,
                available_at=publication(day),
            )
        )
    return out


def parse_cboe_vix(text: str, publication: Publication) -> list[InternationalPoint]:
    """Cboe ``VIX_History.csv``: ``DATE,OPEN,HIGH,LOW,CLOSE`` with ``MM/DD/YYYY`` dates."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    header = [cell.strip().upper() for cell in rows[0]] if rows else []
    if header[:1] != ["DATE"] or "CLOSE" not in header:
        raise ValueError(f"unexpected Cboe VIX header: {header[:5]}")
    index = {
        name: header.index(name) for name in ("OPEN", "HIGH", "LOW", "CLOSE") if name in header
    }
    out: list[InternationalPoint] = []
    for row in rows[1:]:
        if len(row) <= index["CLOSE"]:
            continue
        try:
            month, day, year = row[0].strip().split("/")
            trade_date = date(int(year), int(month), int(day))
        except ValueError:
            continue
        close = _dec(row[index["CLOSE"]])
        if close is None or close <= 0:
            continue
        out.append(
            InternationalPoint(
                series="vix",
                trade_date=trade_date,
                close=close,
                open=_dec(row[index["OPEN"]]) if "OPEN" in index else None,
                high=_dec(row[index["HIGH"]]) if "HIGH" in index else None,
                low=_dec(row[index["LOW"]]) if "LOW" in index else None,
                source=SOURCE_CBOE,
                available_at=publication(trade_date),
            )
        )
    return out


# --- HTTP client (FRED, Cboe) -------------------------------------------------------------


class InternationalBlocked(RuntimeError):
    """A US source refused or could not be reached (non-200, redirect, challenge page,
    timeout): the caller backs that dataset off."""


class InternationalClient:
    """Small throttled GET client for the US sources (one instance per worker)."""

    def __init__(
        self, *, client: httpx.AsyncClient | None = None, request_interval_seconds: float = 3.0
    ) -> None:
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=30,
            follow_redirects=False,
            # httpx's default User-Agent on purpose: FRED's edge resets connections that
            # carry a custom "quant-signal..." agent string (verified 2026-11-28; curl and
            # python-httpx agents answer 200), and no browser identity is faked.
            headers={"Accept": "text/csv,*/*"},
        )
        self.request_interval_seconds = request_interval_seconds
        self._last_request = 0.0

    async def __aenter__(self) -> InternationalClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    async def fetch(self, url: str) -> str:
        loop = asyncio.get_running_loop()
        wait = self._last_request + self.request_interval_seconds - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = loop.time()
        try:
            response = await self.client.get(url)
        except httpx.HTTPError as exc:
            raise InternationalBlocked(f"request failed: {url}: {exc!r}") from exc
        if response.status_code != 200:
            raise InternationalBlocked(f"{url} answered {response.status_code}")
        text = response.content.decode("utf-8-sig", errors="replace")
        if tx.looks_like_html(text):
            raise InternationalBlocked(f"{url} answered an HTML page instead of data")
        return text
