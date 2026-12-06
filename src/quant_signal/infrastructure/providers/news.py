from __future__ import annotations

import codecs
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
GOOGLE_NEWS_SOURCE = "google_news_rss"
SEARXNG_SOURCE = "searxng"


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_FEED_ITEMS = 200
USER_AGENT = "Mozilla/5.0 (compatible; quant-signal-news/1.0)"
_HEADERS = {"User-Agent": USER_AGENT}
# The whole-feed path names no product, project or owner; the older providers keep theirs.
FEED_USER_AGENT = "research-reader/1.0 (rss; low volume)"
_FEED_HEADERS = {"User-Agent": FEED_USER_AGENT}
_ENTITY_DECLARATION = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


class FeedError(ValueError):
    """A feed or search response that must not be parsed (too large, unsafe, malformed)."""


class FeedBlocked(FeedError):
    """The site refused us (403/429, a bot challenge): leave it alone for hours, never retry."""

    def __init__(self, message: str, http: int | None = None) -> None:
        super().__init__(message)
        self.http = http


class FeedHttpError(FeedError):
    """Any other HTTP failure of a feed request."""

    def __init__(self, message: str, http: int | None = None) -> None:
        super().__init__(message)
        self.http = http


_CHALLENGE_MARKERS = ("just a moment", "cf-chl", "attention required", "captcha", "waf")
_XML_PROLOG_ENCODING = re.compile(rb"^\s*<\?xml[^>]*encoding=[\"']([\w.:-]+)[\"']", re.IGNORECASE)


def decode_feed(body: bytes, header_encoding: str | None = None) -> str:
    """Bytes to text: a byte-order mark wins, then the XML prolog, then the HTTP charset,
    then UTF-8; undecodable bytes become U+FFFD instead of failing the whole feed."""
    if body.startswith(codecs.BOM_UTF8):
        return body[len(codecs.BOM_UTF8) :].decode("utf-8", errors="replace")
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return body.decode("utf-16", errors="replace")
    candidates: list[str] = []
    prolog = _XML_PROLOG_ENCODING.match(body[:200])
    if prolog:
        candidates.append(prolog.group(1).decode("ascii", errors="ignore"))
    if header_encoding:
        candidates.append(header_encoding)
    candidates.append("utf-8")
    for name in candidates:
        try:
            codecs.lookup(name)
            return body.decode(name, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


def looks_like_challenge(body: bytes) -> bool:
    head = body[:2000].lower()
    return head.lstrip().startswith((b"<!doctype html", b"<html")) and any(
        marker.encode() in head for marker in _CHALLENGE_MARKERS
    )


async def read_limited(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    limit: int = MAX_RESPONSE_BYTES,
) -> str:
    """GET ``url`` and return the body text, refusing bodies larger than ``limit`` bytes."""
    async with client.stream(
        "GET", url, params=params, headers={**_HEADERS, **(headers or {})}
    ) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise FeedError(f"response from {urlsplit(url).hostname} exceeds {limit} bytes")
        encoding = response.encoding or "utf-8"
    return body.decode(encoding, errors="replace")


def safe_xml_root(xml_text: str) -> ElementTree.Element:
    """Parse untrusted XML; DTDs and entity declarations (entity expansion) are refused."""
    if _ENTITY_DECLARATION.search(xml_text):
        raise FeedError("feed contains a DOCTYPE/ENTITY declaration")
    return ElementTree.fromstring(xml_text)


@dataclass(frozen=True)
class RawHeadline:
    """An unclassified headline pulled from a fetch provider.

    ``published_at`` is a real historical timestamp for RSS sources and is
    only ever the fetch time for search-engine sources that don't expose one
    (see ``SearxNgNewsProvider``) — callers must not treat the latter as
    point-in-time-safe for backfilling history, only for current sentiment.
    """

    headline: str
    url: str
    source: str
    published_at: datetime


def _parse_feed_time(text: str) -> datetime | None:
    """RFC 822 (RSS ``pubDate``) or ISO 8601 (Atom ``published``/``updated``)."""
    text = text.strip()
    if not text:
        return None
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def parse_feed(
    xml_text: str, *, source: str, fetched_at: datetime, base_url: str | None = None
) -> list[RawHeadline]:
    """Parse an RSS 2.0 or Atom document into headlines.

    Items without a title, link or a parseable time are dropped. A publish time in
    the future (a broken feed clock) is clamped to ``fetched_at``. Titles have HTML
    entities decoded (some feeds double-escape) and relative links are resolved against the
    channel link or ``base_url``.
    """
    root = safe_xml_root(xml_text)
    base = (root.findtext("./channel/link") or base_url or "").strip() or base_url or ""
    entries: list[tuple[str, str, str]] = []
    for item in root.findall("./channel/item"):
        entries.append(
            (
                item.findtext("title") or "",
                item.findtext("link") or "",
                item.findtext("pubDate")
                or item.findtext("{http://purl.org/dc/elements/1.1/}date")
                or "",
            )
        )
    atom = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f"{atom}entry"):
        link = ""
        for node in entry.findall(f"{atom}link"):
            if node.get("rel", "alternate") == "alternate" and node.get("href"):
                link = node.get("href", "")
                break
        entries.append(
            (
                entry.findtext(f"{atom}title") or "",
                link,
                entry.findtext(f"{atom}published") or entry.findtext(f"{atom}updated") or "",
            )
        )
    headlines: list[RawHeadline] = []
    for title, link, stamp in entries[:MAX_FEED_ITEMS]:
        title, link = html.unescape(title).strip(), link.strip()
        if link and base and not urlsplit(link).scheme:
            link = urljoin(base, link)
        published_at = _parse_feed_time(stamp)
        if not title or not link or published_at is None:
            continue
        headlines.append(
            RawHeadline(
                headline=title,
                url=link,
                source=source,
                published_at=min(published_at, fetched_at),
            )
        )
    return headlines


@dataclass(frozen=True)
class FeedPoll:
    """Result of one conditional feed request."""

    items: list[Any]
    http: int
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


class RssFeedProvider:
    """Reads whole RSS/Atom feeds from configured URLs (``NEWS_FEED_URLS``).

    Unlike the per-company providers it has no query: each feed's items are matched
    to symbols afterwards (``news_matching.match_symbols``). A self-hosted RSSHub
    route or any publisher feed is just another URL. A feed that fails is logged
    by the caller and skipped; the others still load.
    """

    def __init__(self, urls: list[str], *, client: httpx.AsyncClient | None = None) -> None:
        self.urls = [url.strip() for url in urls if url.strip()]
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=20, follow_redirects=True, headers=_FEED_HEADERS
        )

    async def __aenter__(self) -> RssFeedProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    @staticmethod
    def publisher_host(url: str) -> str:
        """The publisher a feed URL belongs to: a syndication host (feedburner for 中央社) or
        a publisher's several subdomains (Yahoo) collapse to one name, so the same publisher
        is one source however many of its feeds are read."""
        parts = urlsplit(url)
        host = (parts.hostname or "feed").lower()
        if host == "feeds.feedburner.com" and parts.path.lower().startswith("/rsscna"):
            return "cna.com.tw"
        if host == "yahoo.com" or host.endswith(".yahoo.com"):
            return "tw.yahoo.com"
        return host

    @staticmethod
    def source_for(url: str) -> str:
        return f"rss:{RssFeedProvider.publisher_host(url)}"[:64]

    async def fetch_url(self, url: str) -> list[RawHeadline]:
        text = await read_limited(self.client, url, headers=_FEED_HEADERS)
        return parse_feed(
            text, source=self.source_for(url), fetched_at=datetime.now(UTC), base_url=url
        )

    async def poll(
        self,
        url: str,
        *,
        source: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        fetched_at: datetime | None = None,
        parse: Callable[[str], list[Any]] | None = None,
        max_bytes: int = MAX_RESPONSE_BYTES,
        allowed_host: Callable[[str | None], bool] | None = None,
    ) -> FeedPoll:
        """One polite conditional GET: ``If-None-Match`` / ``If-Modified-Since`` when the
        feed handed out validators, so an unchanged feed costs one tiny 304.

        Raises ``FeedBlocked`` on 403/429 or a bot-challenge page (the caller backs off for
        hours and never retries in a loop) and ``FeedHttpError`` on any other bad status.
        ``parse`` replaces the headline parser (the regulator feeds carry more than a
        headline), ``max_bytes`` the size cap of one answer and ``allowed_host`` a check of the
        host that finally answered (after redirects): any other host and the body is never read.
        """
        conditional: dict[str, str] = {}
        if etag:
            conditional["If-None-Match"] = etag
        if last_modified:
            conditional["If-Modified-Since"] = last_modified
        async with self.client.stream(
            "GET", url, headers={**_FEED_HEADERS, **conditional}
        ) as response:
            status = response.status_code
            if allowed_host is not None and not allowed_host(response.url.host):
                raise FeedError(f"{urlsplit(url).hostname} redirected to another host")
            if status == 304:
                return FeedPoll([], 304, etag, last_modified, not_modified=True)
            if status in (403, 429):
                raise FeedBlocked(f"{urlsplit(url).hostname} answered HTTP {status}", status)
            if status >= 400:
                raise FeedHttpError(f"{urlsplit(url).hostname} answered HTTP {status}", status)
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise FeedError(f"response from {urlsplit(url).hostname} is too large")
            new_etag = response.headers.get("etag")
            new_modified = response.headers.get("last-modified")
            encoding = response.encoding
        if looks_like_challenge(bytes(body)):
            raise FeedBlocked(f"{urlsplit(url).hostname} served a bot-check page", status)
        text = decode_feed(bytes(body), encoding)
        if parse is not None:
            return FeedPoll(parse(text), status, new_etag, new_modified)
        items = parse_feed(
            text,
            source=source or self.source_for(url),
            fetched_at=fetched_at or datetime.now(UTC),
            base_url=url,
        )
        return FeedPoll(items, status, new_etag, new_modified)


class GoogleNewsRssProvider:
    """Free, keyless Google News RSS search. ``pubDate`` is a genuine
    historical timestamp, so results are safe to use for point-in-time
    backfill, not just current sentiment."""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(timeout=20, headers=_HEADERS)

    async def __aenter__(self) -> GoogleNewsRssProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    async def fetch(self, query: str) -> list[RawHeadline]:
        text = await read_limited(
            self.client,
            GOOGLE_NEWS_RSS_URL,
            params={"q": query, "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"},
        )
        return parse_feed(text, source=GOOGLE_NEWS_SOURCE, fetched_at=datetime.now(UTC))


SEARXNG_MAX_AGE = timedelta(days=30)


def searxng_published(value: object, fetched_at: datetime) -> datetime:
    """A SearXNG result's own ``publishedDate`` when it is present and plausible (an ISO
    string with or without a zone - naive means UTC - or epoch seconds; not after the fetch
    and not older than 30 days), else the fetch time."""
    moment: datetime | None = None
    try:
        if isinstance(value, bool):
            moment = None
        elif isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(float(value), UTC)
        elif isinstance(value, str) and value.strip():
            text = value.strip()
            if re.fullmatch(r"\d{9,11}(\.\d+)?", text):
                moment = datetime.fromtimestamp(float(text), UTC)
            else:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        moment = None
    if moment is None or moment > fetched_at or fetched_at - moment > SEARXNG_MAX_AGE:
        return fetched_at
    return moment.astimezone(UTC)


class SearxNgNewsProvider:
    """Queries a self-hosted SearxNG instance through the authenticated
    ``searxng-proxy`` service. News engines usually report a ``publishedDate``; it is used
    when plausible (``searxng_published``), otherwise the result is stamped with the fetch
    time. ``available_at`` is always the fetch time (set by the caller)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.api_key = api_key
        self._owned_client = client is None
        self.client = client or httpx.AsyncClient(timeout=20, headers=_HEADERS)

    async def __aenter__(self) -> SearxNgNewsProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owned_client:
            await self.client.aclose()

    async def fetch(self, query: str, *, fetched_at: datetime | None = None) -> list[RawHeadline]:
        text = await read_limited(
            self.client,
            f"{self.base_url}/search",
            params={"q": query, "category": "news"},
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        payload = json.loads(text)
        fetched_at = fetched_at or datetime.now(UTC)
        headlines: list[RawHeadline] = []
        results = payload.get("results", []) if isinstance(payload, dict) else []
        for result in results[:MAX_FEED_ITEMS]:
            if not isinstance(result, dict):
                continue
            title = str(result.get("title") or "").strip()
            url = str(result.get("url") or "").strip()
            if not title or not url:
                continue
            headlines.append(
                RawHeadline(
                    headline=title,
                    url=url,
                    source=SEARXNG_SOURCE,
                    published_at=searxng_published(result.get("publishedDate"), fetched_at),
                )
            )
        return headlines
