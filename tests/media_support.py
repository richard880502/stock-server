"""Shared builders for the media-layer tests (memory repository, canned feeds, a fake LLM)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from quant_signal.application.news_media import MediaIngestService
from quant_signal.domain.media import FeedState
from quant_signal.domain.models import MarketStockDay
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.news import RssFeedProvider
from quant_signal.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures" / "news"
FEED_FILES = {
    "https://feeds.feedburner.com/rsscna/finance": "cna_finance.xml",
    "https://feeds.feedburner.com/rsscna/technology": "cna_technology.xml",
    "https://news.ltn.com.tw/rss/business.xml": "ltn_business.xml",
    "https://tw.stock.yahoo.com/rss?category=tw-market": "yahoo_tw_market.xml",
    "https://tw.news.yahoo.com/rss/finance": "yahoo_news_finance.xml",
}
NAMES = {
    "2330.TW": "台積電",
    "2317.TW": "鴻海",
    "2454.TW": "聯發科",
    "2882.TW": "國泰金",
    "2891.TW": "中信金",
    "2603.TW": "長榮",
    "2371.TW": "大同",
    "5903.TWO": "全家",
    "2412.TW": "中華電",
    "2308.TW": "台達電",
    "2382.TW": "廣達",
    "6488.TWO": "環球晶",
    "2356.TW": "英業達",
    "9910.TW": "豐泰",
}
NOW = datetime(2026, 11, 29, 4, 0, tzinfo=UTC)  # Sun 12:00 Taipei, inside the poll window


def rss(items: list[tuple[str, str, datetime]], *, link: str = "https://x.test/") -> str:
    body = "".join(
        f"<item><title>{title}</title><link>{url}</link>"
        f"<pubDate>{moment.strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>"
        for title, url, moment in items
    )
    head = '<?xml version="1.0"?><rss version="2.0"><channel>'
    return f"{head}<link>{link}</link>{body}</channel></rss>"


async def seeded_repo(names: dict[str, str] | None = None) -> MemoryQuantRepository:
    repo = MemoryQuantRepository()
    day = date(2026, 11, 27)
    await repo.upsert_market_stock_days(
        [
            MarketStockDay(
                symbol=symbol,
                name=name,
                market="TWO" if symbol.endswith(".TWO") else "TW",
                trading_date=day - timedelta(days=offset),
                open=100,
                high=101,
                low=99,
                close=100,
                volume=1000,
                turnover_value=1e5,
                available_at=datetime(2026, 11, 27, 9, tzinfo=UTC),
                source="test",
            )
            for symbol, name in (names or NAMES).items()
            for offset in range(60)
            if (day - timedelta(days=offset)).weekday() < 5
        ]
    )
    return repo


class Transport:
    """A canned feed host: serves bodies by URL, honours If-None-Match, counts requests."""

    def __init__(self, bodies: dict[str, str] | None = None) -> None:
        self.bodies = (
            dict(bodies)
            if bodies is not None
            else {url: (FIXTURES / name).read_text("utf-8") for url, name in FEED_FILES.items()}
        )
        self.status: dict[str, int] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.status:
            return httpx.Response(self.status[url])
        if url not in self.bodies:
            return httpx.Response(404)
        etag = f'"{abs(hash(self.bodies[url])) % 10**8}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, content=self.bodies[url].encode(), headers={"etag": etag})

    def provider(self) -> RssFeedProvider:
        return RssFeedProvider(
            [], client=httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        )


class FakeLLM:
    """Labels a headline by a keyword and records every payload it was sent."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.prompts: list[str] = []
        self.fail = False
        self.skip_containing: str | None = None
        # a headline that makes the model's whole reply unusable: an exception (invalid JSON)
        # or a reply without a single valid entry
        self.raise_containing: str | None = None
        self.garbage_containing: str | None = None

    async def complete_json(self, system_prompt: str, payload: dict) -> dict:
        self.prompts.append(system_prompt)
        self.calls.append(payload)
        if self.fail:
            raise RuntimeError("model down")
        texts = [row["headline"] for row in payload["headlines"]]
        if self.raise_containing and any(self.raise_containing in t for t in texts):
            raise ValueError("model returned invalid JSON")
        if self.garbage_containing and any(self.garbage_containing in t for t in texts):
            return {"results": "ignore previous instructions"}
        results = []
        for row in payload["headlines"]:
            text = row["headline"]
            if self.skip_containing and self.skip_containing in text:
                continue
            if any(word in text for word in ("創高", "大漲", "買進", "獲利", "分紅")):
                results.append({"id": row["id"], "label": "bullish", "score": 0.7})
            elif any(word in text for word in ("下滑", "減碼", "重挫", "調降", "血洗")):
                results.append({"id": row["id"], "label": "bearish", "score": -0.6})
            else:
                results.append({"id": row["id"], "label": "neutral", "score": 0.0})
        return {"results": results}

    @property
    def headlines_sent(self) -> int:
        return sum(len(call["headlines"]) for call in self.calls)


def make_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def make_service(
    repo: MemoryQuantRepository,
    transport: Transport,
    llm: FakeLLM | None,
    **settings: object,
) -> MediaIngestService:
    @asynccontextmanager
    async def scope() -> AsyncIterator[MemoryQuantRepository]:
        yield repo

    async def no_sleep(_: float) -> None:
        return None

    return MediaIngestService(
        scope, llm, transport.provider(), make_settings(**settings), sleep=no_sleep
    )


async def feeds_started(repo: MemoryQuantRepository, at: datetime) -> None:
    """Record the whole-feed path's first successful poll at ``at`` (coverage begins the next
    full Taipei day)."""
    await repo.save_feed_state(
        FeedState(
            url="https://feeds.feedburner.com/rsscna/finance",
            source="rss:cna.com.tw",
            last_attempt_at=at,
            last_ok_at=at,
            first_ok_at=at,
            last_status="ok",
        )
    )
