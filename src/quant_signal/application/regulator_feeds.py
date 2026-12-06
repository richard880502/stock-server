"""Regulator notices (主管機關公告): the Financial Supervisory Commission's official RSS feeds.

Terms (checked 2026-12-05, https://www.fsc.gov.tw/ch/main.jsp?websitelink=rss.jsp&mtitle=RSS):
"金融監督管理委員會所提供之RSS格式，僅提供使用者閱讀。所有內容（包括著作、圖片、檔案、資訊、
資料）版權相關權為新聞合法權利人所有。" So the feeds are for reading: this system shows the title
and a link to the original and counts items, nothing more. robots.txt only keeps a crawler out of
``/uploaddowndoc``; the feeds are the published subscription routes.

Hard boundary: these items are display and counting only. They live in their own table, are
never classified, and no media aggregate, sentiment score, attention count, screener metric or
AI prompt reads them (``tests/test_regulator_boundary.py`` pins each path).

One cycle (``RegulatorIngestService.run_cycle``), run by ``workers/news.py`` every minute and
doing real work only when a feed is due, through the same budget / guard / conditional-request
code as the media feeds (``news_feeds.plan_polls`` with this family's own policy,
``feed_poll.guarded_poll``, ``news_feeds.charge_attempt`` / ``after_attempt``).
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from quant_signal.application.feed_poll import guarded_poll
from quant_signal.application.news_feeds import (
    FeedSpec,
    PollPolicy,
    after_attempt,
    charge_attempt,
    plan_polls,
)
from quant_signal.application.news_matching import clean_company_name, clean_text
from quant_signal.domain.media import FeedState
from quant_signal.domain.regulator import (
    STATE_SOURCE_PREFIX,
    Kind,
    RegulatorNotice,
    host_is_fsc,
    url_is_fsc,
)
from quant_signal.infrastructure.providers.news import (
    RssFeedProvider,
    safe_xml_root,
)
from quant_signal.settings import Settings

logger = logging.getLogger(__name__)
TAIPEI = ZoneInfo("Asia/Taipei")

FSC_HOST = "www.fsc.gov.tw"
# The four subscription routes the FSC lists on its RSS page (each includes the commission and
# its bureaus). The page also lists 法規草案預告, 徵才, 首長行程 and 招標 feeds; they are not
# regulatory events a stock investor needs and are not read.
FEEDS: tuple[tuple[Kind, str], ...] = (
    ("press", f"https://{FSC_HOST}/RSS/Messages?serno=201202290009&language=chinese"),
    ("announcement", f"https://{FSC_HOST}/RSS/Messages?serno=201202290001&language=chinese"),
    ("penalty", f"https://{FSC_HOST}/RSS/Messages?serno=201202290003&language=chinese"),
    ("interpretation", f"https://{FSC_HOST}/RSS/Newlaw?serno=201202290008&language=chinese"),
)
KIND_BY_SOURCE = {f"{STATE_SOURCE_PREFIX}{kind}": kind for kind, _ in FEEDS}
# The 新聞稿 feed holds three and a half years (590 items, 1.7 MB uncompressed in 2026-12);
# the cap is far above that so a growing archive never makes the feed unreadable.
MAX_RESPONSE_BYTES = 12 * 1024 * 1024
MAX_FEED_ITEMS = 2000
# A listed-company link is only made for the penalty kind: that is where a title names the
# company that was sanctioned.
MATCHED_KINDS = frozenset({"penalty"})
NAMES_TTL = timedelta(hours=6)
FEED_SPACING_SECONDS = 2.5


def regulator_policy(settings: Settings) -> PollPolicy:
    return PollPolicy(
        settings.regulator_feed_enabled,
        settings.regulator_feed_window,
        settings.regulator_feed_poll_minutes,
        settings.regulator_feed_requests_per_day,
    )


def regulator_specs() -> list[FeedSpec]:
    return [
        FeedSpec(url=url, source=f"{STATE_SOURCE_PREFIX}{kind}", host=FSC_HOST)
        for kind, url in FEEDS
    ]


def _external_id(link: str, guid: str) -> str:
    """The feed's own record number: ``<table>:<serial>`` from the link's ``dtable`` and
    ``dataserno`` (``Penalty:202609240002``); a hash of the link when it has neither."""
    query = parse_qs(urlsplit(link).query)
    table, serial = query.get("dtable"), query.get("dataserno")
    if table and serial:
        return f"{table[0]}:{serial[0]}"[:64]
    return hashlib.sha1((guid or link).encode()).hexdigest()


def _published_on(text: str, fetched_at: datetime) -> date | None:
    """The calendar date of an RFC 822 ``pubDate``. The FSC writes a date only, as midnight
    GMT (``Thu, 24 Sep 2026 00:00:00 GMT``): that date is the publisher's own day, not a
    moment, so it is read as written. Any other time of day is converted to Taipei time. A
    date after the fetch day (a broken clock) is clamped to it."""
    text = text.strip()
    if not text:
        return None
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if moment.utcoffset() == timedelta(0) and (moment.hour, moment.minute, moment.second) == (
        0,
        0,
        0,
    ):
        day = moment.date()
    else:
        day = moment.astimezone(TAIPEI).date()
    return min(day, fetched_at.astimezone(TAIPEI).date())


def parse_regulator_feed(
    xml_text: str, *, kind: Kind, fetched_at: datetime
) -> list[RegulatorNotice]:
    """An FSC RSS 2.0 document as notices of ``kind``.

    Items without a title, a readable date or a link on an FSC host (``http(s)``) are dropped.
    Titles are unescaped (some links and titles are escaped twice) and cleaned; the body is ignored.
    """
    root = safe_xml_root(xml_text)
    notices: list[RegulatorNotice] = []
    for item in root.findall("./channel/item")[:MAX_FEED_ITEMS]:
        title = clean_text(html.unescape(item.findtext("title") or ""))
        link = html.unescape((item.findtext("link") or "").strip())
        guid = html.unescape((item.findtext("guid") or "").strip())
        published = _published_on(item.findtext("pubDate") or "", fetched_at)
        if not title or published is None or not url_is_fsc(link):
            continue
        notices.append(
            RegulatorNotice(
                kind=kind,
                external_id=_external_id(link, guid),
                title=title,
                url=link,
                published_on=published,
                first_seen_at=fetched_at,
            )
        )
    return notices


# What may stand before the penalised party's name in a title: who acted and the verb.
_LEAD_INS = (
    "金融監督管理委員會",
    "行政院金融監督管理委員會",
    "金管會",
    "本會",
    "對於",
    "對",
    "核處",
    "裁處",
    "處分",
    "核予",
    "予以",
    "糾正",
    "函請",
)
_OPENERS = "「『【([（ "
# The company's legal ending: the short name must be followed by one of these.
_COMPANY_ENDINGS = ("股份有限公司", "公司")
# Right after the ending, these mean the title goes on to name another party or a parent.
_NEXT_PARTY = "之及與暨和、,，;；"


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("臺", "台")


class PenalisedParty:
    """Finds the listed company a penalty title is *about*, and nothing more.

    A link on a sanction is reputationally sensitive, so it is made only when the title starts
    (after a lead-in such as 對 or 核處) with a listed short name that is immediately followed
    by 股份有限公司 or 公司. A name that merely appears somewhere in the title (an audited
    company, a fund's holdings), a subsidiary (永豐金證券股份有限公司 is not 永豐金), a
    title naming several parties and a short name shared by two symbols all get no link.
    """

    def __init__(self, names: dict[str, str]) -> None:
        by_name: dict[str, set[str]] = {}
        for symbol, raw in names.items():
            name = _fold(clean_company_name(raw))
            if len(name) >= 2:
                by_name.setdefault(name, set()).add(symbol)
        self._by_name = by_name
        self._longest = max(map(len, by_name), default=0)

    def match(self, title: str) -> list[str]:
        text = _fold(clean_text(title))
        while True:
            for lead in (*_LEAD_INS, *_OPENERS):
                if text.startswith(lead):
                    text = text[len(lead) :].lstrip()
                    break
            else:
                break
        for size in range(min(self._longest, len(text)), 1, -1):
            symbols = self._by_name.get(text[:size])
            if not symbols:
                continue
            rest = text[size:]
            ending = next((e for e in _COMPANY_ENDINGS if rest.startswith(e)), None)
            if ending is None or rest[len(ending) : len(ending) + 1] in tuple(_NEXT_PARTY):
                continue
            return sorted(symbols) if len(symbols) == 1 else []
        return []


def match_symbols(notice: RegulatorNotice, party: PenalisedParty) -> list[str]:
    """The listed company a penalty names as the penalised party (empty when unsure). Only
    penalties are matched."""
    if notice.kind not in MATCHED_KINDS:
        return []
    return party.match(notice.title)


async def rematch_symbols(repository_factory: Callable[[], Any], at: datetime) -> tuple[int, int]:
    """Maintenance only (never run by the poll): decide every stored penalty's link again
    against today's name list, overwriting what was there (a wrong link is removed) and
    stamping ``symbols_matched_at`` with ``at`` on each row that changed. Returns
    ``(examined, changed)``."""
    async with repository_factory() as repo:
        names = await repo.news_universe_names()
        party = PenalisedParty(names)
        return await repo.rematch_regulator_symbols(lambda n: match_symbols(n, party), at)


@dataclass
class RegulatorRunReport:
    polled: int = 0
    ok: int = 0
    blocked: int = 0
    errors: int = 0
    parsed: int = 0
    stored: int = 0
    linked: int = 0
    requests_today: int = 0
    notes: list[str] = field(default_factory=list)

    def worked(self) -> bool:
        return bool(self.polled)


class RegulatorIngestService:
    def __init__(
        self,
        repository_factory: Callable[[], Any],
        provider: RssFeedProvider | None,
        settings: Settings,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._repo = repository_factory
        self.provider = provider
        self.settings = settings
        self._sleep = sleep
        self._index: PenalisedParty | None = None
        self._index_at: datetime | None = None
        # Feeds requested by this process, so a state that could not be saved never turns
        # into a request every minute.
        self._attempted: dict[str, datetime] = {}

    async def run_cycle(self, now: datetime) -> RegulatorRunReport:
        report = RegulatorRunReport()
        try:
            await self._poll_and_store(now, report)
        except Exception:
            logger.exception("regulator feed cycle failed")
            report.notes.append("feed cycle failed")
        if report.worked():
            logger.info(
                "regulator notices: polled %s feeds (%s ok, %s blocked, %s failed), "
                "%s items parsed, %s stored, %s linked to a listed company, "
                "%s feed requests today",
                report.polled,
                report.ok,
                report.blocked,
                report.errors,
                report.parsed,
                report.stored,
                report.linked,
                report.requests_today,
            )
        return report

    async def _poll_and_store(self, now: datetime, report: RegulatorRunReport) -> None:
        if self.provider is None:
            return
        specs = regulator_specs()
        async with self._repo() as repo:
            states = [
                s for s in await repo.feed_states() if s.source.startswith(STATE_SOURCE_PREFIX)
            ]
        policy = regulator_policy(self.settings)
        interval = timedelta(minutes=policy.poll_minutes)
        due = [
            spec
            for spec in plan_polls(specs, states, now, self.settings, policy)
            if spec.url not in self._attempted or now - self._attempted[spec.url] >= interval
        ]
        today = now.astimezone(TAIPEI).date()
        report.requests_today = sum(s.requests_count for s in states if s.requests_day == today)
        if not due:
            return
        backoff = timedelta(hours=self.settings.news_feed_backoff_hours)
        by_url = {s.url: s for s in states}
        found: list[RegulatorNotice] = []
        for number, spec in enumerate(due):
            if number:
                await self._sleep(FEED_SPACING_SECONDS)
            kind: Kind = KIND_BY_SOURCE[spec.source]  # type: ignore[assignment]
            # the request is charged (budget, attempt time) before it is made
            state = charge_attempt(by_url.get(spec.url), spec, now)
            self._attempted[spec.url] = now
            if not await self._save_state(state):
                # an uncharged request would escape the daily budget: do not send it
                report.notes.append("charge not saved; request skipped")
                continue
            report.polled += 1
            report.requests_today += 1
            result = await guarded_poll(
                lambda etag, modified, spec=spec, kind=kind: self.provider.poll(  # type: ignore[union-attr]
                    spec.url,
                    source=spec.source,
                    etag=etag,
                    last_modified=modified,
                    fetched_at=now,
                    parse=lambda text, kind=kind: parse_regulator_feed(
                        text, kind=kind, fetched_at=now
                    ),
                    max_bytes=MAX_RESPONSE_BYTES,
                    allowed_host=host_is_fsc,
                ),
                spec,
                state,
                backoff,
                log=logger,
                label="regulator feed",
            )
            if result.status in ("ok", "not_modified"):
                report.ok += 1
            elif result.status == "blocked":
                report.blocked += 1
            else:
                report.errors += 1
            by_url[spec.url] = after_attempt(
                state,
                spec,
                now,
                status=result.status,
                http=result.http,
                items=len(result.items),
                etag=result.etag,
                last_modified=result.last_modified,
                backoff=backoff,
                interval=interval,
                charged=True,
            )
            await self._save_state(by_url[spec.url])
            found.extend(result.items)
        report.parsed = len(found)
        if found:
            await self._store(found, now, report)

    async def _save_state(self, state: FeedState) -> bool:
        try:
            async with self._repo() as repo:
                await repo.save_feed_state(state)
        except Exception:
            # the in-process attempt record still spaces the next request by the interval
            logger.exception("could not save the poll state of %s", state.url)
            return False
        return True

    async def _name_index(self, now: datetime) -> PenalisedParty:
        if self._index is None or self._index_at is None or now - self._index_at > NAMES_TTL:
            async with self._repo() as repo:
                names = await repo.news_universe_names()
            self._index = await asyncio.to_thread(PenalisedParty, names)
            self._index_at = now
        return self._index

    async def _store(
        self, notices: list[RegulatorNotice], now: datetime, report: RegulatorRunReport
    ) -> None:
        async with self._repo() as repo:
            known = await repo.known_regulator_notices(notices)
        # a link is decided once, when a notice is first stored, against the names of that day
        fresh = [n for n in notices if (n.source, n.kind, n.external_id) not in known]
        if any(n.kind in MATCHED_KINDS for n in fresh):
            party = await self._name_index(now)
            fresh = [
                n.model_copy(update={"symbols": match_symbols(n, party), "symbols_matched_at": now})
                for n in fresh
            ]
        report.linked = sum(1 for n in fresh if n.symbols)
        async with self._repo() as repo:
            report.stored = await repo.upsert_regulator_notices(fresh)
