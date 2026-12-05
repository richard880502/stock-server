"""PTT Stock board reader: a polite, anonymous, low-volume reader and pure HTML parsers.

Checked live on 2026-11-28/29 (about 30 requests, at least 3 s apart, one at a time):

- ``https://www.ptt.cc/robots.txt``: ``User-agent: *`` / ``Allow: /`` with the Content-Signal
  ``search=yes,ai-train=no,use=reference`` (``ai-input`` is not stated, so neither granted nor
  restricted). Named training/AI-agent crawlers are disallowed; a generic research reader is
  not among them. We never train on the content and send the AI numbers only.
- ``https://www.ptt.cc/index.ua.html`` (使用者條款 2.0.1): binds registered users, regulates
  what they post, and licenses posts to the *site* for non-profit use. It says nothing about
  automated reading of public pages. We store no body and no author, keep only a truncated
  title for 30 days and publish counts only.
- ``/bbs/Stock/index.html`` answers 200 anonymously, with no ``over18`` cookie. We never send
  one: if a response is the age-confirmation page we stop (treated as a block).
- Pages carry a hidden ``cdn-cgi/content?id=...`` link (a Cloudflare bot trap): nothing is
  ever followed except the board's own ``/bbs/<board>/index<N>.html`` and post paths.

What the markup looks like (all parsers below are tested against trimmed real pages):

- an index row is ``<div class="r-ent">`` with ``nrec`` (a ``hl f1|f2|f3`` span holding ``爆``,
  ``1``-``99``, or nothing), ``title`` (an ``<a href="/bbs/Stock/M.<epoch>.A.<id>.html">``, or
  plain text ``(本文已被刪除) [<author>]`` for a deleted post), ``author``, ``date`` and ``mark``.
  Pinned announcements come after ``<div class="r-list-sep">``.
- the paging bar has ``‹ 上頁`` with the previous page's ``index<N>.html``.
- on a post page every comment is ``<div class="push">`` whose first span is the tag
  ``推`` / ``噓`` / ``→``; we only count those tags.

The negative score forms ``X1``..``X9`` / ``XX`` follow PTT's documented convention but did not
appear on any of the pages read, so they are covered by constructed rows in the tests only.
"""

from __future__ import annotations

import asyncio
import hashlib
import html as htmllib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx

from quant_signal.application.news_matching import clean_text
from quant_signal.domain.social import KNOWN_CATEGORIES, OTHER_CATEGORY

TAIPEI = ZoneInfo("Asia/Taipei")
BASE_URL = "https://www.ptt.cc"
USER_AGENT = "research-reader/1.0 (aggregate statistics; low volume)"
MIN_INTERVAL_SECONDS = 3.0
MAX_INDEX_BYTES = 512 * 1024
MAX_POST_BYTES = 3 * 1024 * 1024
TITLE_LIMIT = 120
DEFAULT_HOLD_HOURS = 12.0
AGE_GATE_HOLD_HOURS = 24.0


class PttError(Exception):
    """Base class: this fetch did not give usable data."""


class PttBlocked(PttError):
    """403 / 429 / a challenge or age-gate page / unexpected redirect: back off for hours."""

    def __init__(self, reason: str, hold_hours: float = DEFAULT_HOLD_HOURS) -> None:
        super().__init__(reason)
        self.reason = reason
        self.hold_hours = hold_hours


class PttMarkupError(PttError):
    """The page does not look like the markup we know; treated like a block by the job."""


class PttBudgetExhausted(PttError):
    """The request allowance of this run (or day) is used up."""


class PttFetchError(PttError):
    """A transient failure (timeout, 5xx); the run ends, nothing is retried in a loop."""


class PttGone(PttError):
    """A post page that no longer exists (404)."""


@dataclass(frozen=True)
class IndexRow:
    post_id: str
    fetch_key: str  # "M.1795869758.A.457": the post file name, kept only to read its pushes
    category: str
    is_reply: bool
    title: str
    net_pushes: int
    posted_at: datetime
    pinned: bool = False


@dataclass(frozen=True)
class IndexPage:
    rows: list[IndexRow] = field(default_factory=list)
    deleted: int = 0
    previous_path: str | None = None


@dataclass(frozen=True)
class PushCounts:
    pushes: int
    boos: int
    arrows: int

    @property
    def comments(self) -> int:
        return self.pushes + self.boos + self.arrows


# --- pure parsers ------------------------------------------------------------------------------

_CONTAINER = 'class="r-list-container'
_ROW_START = re.compile(r'<div class="r-ent">')
_NREC = re.compile(r'<div class="nrec">(.*?)</div>', re.S)
_TITLE_BLOCK = re.compile(r'<div class="title">(.*?)</div>', re.S)
_LINK = re.compile(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
# A row whose post is gone: "(本文已被刪除) [id]" by its author, "(已被 id 刪除)" or
# "(本文已被移除) <id>: reason" by a moderator. None of them has a link.
_GONE = re.compile(r"\([^()]*已被[^()]*(?:刪除|移除)\)")
_TAGS = re.compile(r"<[^>]+>")
_POST_FILE = re.compile(r"^(?P<key>[MG]\.(?P<epoch>\d{9,11})\.[A-Z]\.[0-9A-Za-z]{3})\.html$")
_PAGE_FILE = re.compile(r"^index(?P<n>\d*)\.html$")
_PREVIOUS = re.compile(r'<a[^>]*href="([^"]+)"[^>]*>\s*(?:&lsaquo;|‹)\s*上頁\s*</a>')
_TITLE_TAG = re.compile(r"^\s*((?:(?:Re|Fw)\s*:\s*)*)\[([^\]]{1,8})\]", re.IGNORECASE)
_REPLY = re.compile(r"^\s*Re\s*:", re.IGNORECASE)
_PUSH_TAG = re.compile(r'<div class="push">\s*<span class="[^"]*push-tag">([^<]*)</span>')


def make_post_id(board: str, path: str) -> str:
    """Stable id of a post: sha256 of board and path, truncated (the path itself is not stored)."""
    return hashlib.sha256(f"{board}:{path}".encode()).hexdigest()[:16]


def parse_net_pushes(text: str) -> int:
    """The score shown beside a row: ``爆`` (>= 100) -> 100, ``XX`` (<= -100) -> -100,
    ``X3`` -> -30, a number as is, blank -> 0. The result is a clamped indicator, not a count."""
    value = text.strip()
    if not value:
        return 0
    if value == "爆":
        return 100
    if value == "XX":
        return -100
    if re.fullmatch(r"X\d", value):
        return -10 * int(value[1:])
    if re.fullmatch(r"\d{1,3}", value):
        return int(value)
    raise PttMarkupError(f"unexpected push score {value!r}")


def split_title(raw: str) -> tuple[str, bool, str]:
    """``(clean title, is a reply, category)``; category is one of the known tags or 其他."""
    title = clean_text(htmllib.unescape(_TAGS.sub("", raw)), limit=TITLE_LIMIT)
    match = _TITLE_TAG.match(title)
    category = OTHER_CATEGORY
    if match and match.group(2).strip() in KNOWN_CATEGORIES:
        category = match.group(2).strip()
    return title, bool(_REPLY.match(title)), category


def _row_from_block(block: str, board: str, *, pinned: bool) -> IndexRow | None:
    """One ``r-ent`` block -> a row, or ``None`` for a deleted post; raises on odd markup."""
    title_match = _TITLE_BLOCK.search(block)
    nrec_match = _NREC.search(block)
    if title_match is None or nrec_match is None:
        raise PttMarkupError("index row without title or score")
    link = _LINK.search(title_match.group(1))
    if link is None:
        if _GONE.search(title_match.group(1)):
            return None  # deleted or removed: no path, and the text carries an author id
        raise PttMarkupError("index row without a link")
    path = htmllib.unescape(link.group(1))
    prefix = f"/bbs/{board}/"
    file = path.removeprefix(prefix) if path.startswith(prefix) else ""
    post = _POST_FILE.match(file)
    if post is None:
        raise PttMarkupError("index row with an unknown post path")
    title, is_reply, category = split_title(link.group(2))
    net = parse_net_pushes(htmllib.unescape(_TAGS.sub("", nrec_match.group(1))))
    return IndexRow(
        post_id=make_post_id(board, path),
        fetch_key=post.group("key"),
        category=category,
        is_reply=is_reply,
        title=title,
        net_pushes=net,
        posted_at=datetime.fromtimestamp(int(post.group("epoch")), UTC),
        pinned=pinned,
    )


def parse_index(page: str, board: str = "Stock") -> IndexPage:
    """Rows, deleted-row count and the previous-page path of a board index page."""
    if _CONTAINER not in page:
        raise PttMarkupError("not a board index page")
    body = page[page.index(_CONTAINER) :]
    main, separator, pinned_part = body.partition('<div class="r-list-sep">')
    rows: list[IndexRow] = []
    deleted = 0
    for part, pinned in ((main, False), (pinned_part if separator else "", True)):
        starts = [m.start() for m in _ROW_START.finditer(part)]
        for begin, end in zip(starts, [*starts[1:], len(part)][: len(starts)], strict=True):
            row = _row_from_block(part[begin:end], board, pinned=pinned)
            if row is None:
                deleted += 1
            else:
                rows.append(row)
    if not rows and not deleted:
        raise PttMarkupError("index page without rows")
    previous = _PREVIOUS.search(page)
    previous_path = htmllib.unescape(previous.group(1)) if previous else None
    if previous_path is not None and not valid_index_path(previous_path, board):
        raise PttMarkupError("unexpected previous-page link")
    return IndexPage(rows=rows, deleted=deleted, previous_path=previous_path)


def parse_push_counts(page: str) -> PushCounts:
    """Totals of 推 / 噓 / → of a post page; comment text and user ids are never read."""
    if 'id="main-content"' not in page:
        raise PttMarkupError("not a post page")
    tally = {"推": 0, "噓": 0, "→": 0}
    for tag in _PUSH_TAG.findall(page):
        key = tag.strip()
        if key in tally:
            tally[key] += 1
    return PushCounts(pushes=tally["推"], boos=tally["噓"], arrows=tally["→"])


def valid_index_path(path: str, board: str = "Stock") -> bool:
    prefix = f"/bbs/{board}/"
    return path.startswith(prefix) and _PAGE_FILE.match(path.removeprefix(prefix)) is not None


def valid_post_key(key: str) -> bool:
    return _POST_FILE.match(f"{key}.html") is not None


# --- response classification ---------------------------------------------------------------------

# Markers that only ever appear on a Cloudflare interstitial.
_CHALLENGE_MARKERS = (
    "cf-chl-",
    "Just a moment...",
    "cf-browser-verification",
)
# Cloudflare also injects its passive detection script (``/cdn-cgi/challenge-platform/…/jsd/…``)
# into ordinary 200 pages, so on its own this is a challenge only when the page carries no
# board or post markup (seen live 2026-11-29: the normal index page contains it).
_PASSIVE_SCRIPT_MARKERS = ("challenge-platform",)
_CONTENT_MARKERS = (
    'class="r-ent"',
    'id="main-container"',
    'id="main-content"',
    'class="bbs-screen',
)
_AGE_GATE_MARKERS = ("/ask/over18", 'name="over18"')


def classify_response(status: int, location: str | None, text: str) -> None:
    """Raise for anything that is not a normal page; returns ``None`` for a usable one."""
    if 300 <= status < 400:
        if location and "over18" in location:
            raise PttBlocked("age confirmation page", AGE_GATE_HOLD_HOURS)
        raise PttBlocked(f"unexpected redirect ({status})")
    if status in (403, 429):
        raise PttBlocked(f"HTTP {status}")
    if status == 503 and any(
        marker in text for marker in (*_CHALLENGE_MARKERS, *_PASSIVE_SCRIPT_MARKERS)
    ):
        raise PttBlocked("challenge page")
    if any(marker in text for marker in _AGE_GATE_MARKERS):
        raise PttBlocked("age confirmation page", AGE_GATE_HOLD_HOURS)
    if any(marker in text for marker in _CHALLENGE_MARKERS):
        raise PttBlocked("challenge page")
    if any(marker in text for marker in _PASSIVE_SCRIPT_MARKERS) and not any(
        marker in text for marker in _CONTENT_MARKERS
    ):
        raise PttBlocked("challenge page")
    if status == 404:
        raise PttGone("HTTP 404")
    if status >= 500:
        raise PttFetchError(f"HTTP {status}")
    if status != 200:
        raise PttBlocked(f"unexpected HTTP {status}")


# --- polite client -----------------------------------------------------------------------------


class RequestGate:
    """One request at a time, never closer together than ``interval`` seconds, hard budget.

    ``clock`` and ``sleep`` are injectable so tests run without real waiting.
    """

    def __init__(
        self,
        budget: int,
        interval: float = MIN_INTERVAL_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.budget = max(budget, 0)
        self.interval = max(interval, MIN_INTERVAL_SECONDS)
        self.used = 0
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._lock = asyncio.Lock()

    @property
    def remaining(self) -> int:
        return self.budget - self.used

    async def acquire(self) -> None:
        async with self._lock:
            if self.used >= self.budget:
                raise PttBudgetExhausted("request budget used up")
            if self._last is not None:
                wait = self.interval - (self._clock() - self._last)
                if wait > 0:
                    await self._sleep(wait)
            self._last = self._clock()
            self.used += 1


class PttClient:
    """Anonymous GETs of index and post pages through a :class:`RequestGate`."""

    def __init__(
        self,
        gate: RequestGate,
        *,
        board: str = "Stock",
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.gate = gate
        self.board = board
        self._owned = http is None
        self._http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(20.0),
            headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
            follow_redirects=False,
        )

    async def __aenter__(self) -> PttClient:
        return self

    async def __aexit__(self, *exc) -> None:
        if self._owned:
            await self._http.aclose()

    async def _get(self, path: str, limit: int) -> str:
        await self.gate.acquire()
        try:
            async with self._http.stream("GET", f"{BASE_URL}{path}") as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise PttMarkupError(f"response exceeds {limit} bytes")
                status, location = response.status_code, response.headers.get("location")
        except httpx.HTTPError as error:
            raise PttFetchError(type(error).__name__) from error
        text = bytes(body).decode("utf-8", errors="replace")
        classify_response(status, location, text)
        return text

    async def fetch_index(self, path: str | None = None) -> IndexPage:
        """The newest index page, or a previous one named by a parsed ``previous_path``."""
        target = path or f"/bbs/{self.board}/index.html"
        if not valid_index_path(target, self.board):
            raise PttMarkupError("refusing to fetch an unknown index path")
        return parse_index(await self._get(target, MAX_INDEX_BYTES), self.board)

    async def fetch_push_counts(self, fetch_key: str) -> PushCounts | None:
        """Totals of a post's comments, or ``None`` when the post no longer exists."""
        if not valid_post_key(fetch_key):
            raise PttMarkupError("refusing to fetch an unknown post key")
        try:
            return parse_push_counts(
                await self._get(f"/bbs/{self.board}/{fetch_key}.html", MAX_POST_BYTES)
            )
        except PttGone:
            return None
