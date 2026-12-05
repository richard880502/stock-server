"""Pure rules of the announcement-and-coverage timeline: sessions, timestamps, linking, lead.

No I/O and no LLM. Everything here is deterministic so each rule can be tested on its own.

Linking rule (media report -> official announcement), per stock:

1. The report is dated from 3 days before to 5 days after the announcement.
2. It says something about the same thing: it contains one of the *topic words* of the
   announcement's topic (the classifier's category, or 法說 / 財報 for the announcements the
   classifier files under "other"; see ``TOPICS``), or it shares a *distinctive term* with
   the announcement title (a run of four or more characters that is not boilerplate, not the
   company's own name; or a Latin word of four letters or more).
3. A report published MORE than the simultaneous tolerance (one hour) BEFORE the announcement
   links only through at least one shared distinctive term: previews of scheduled events
   (monthly revenue, an investor conference) use the same topic words every month, so a topic
   hit alone proves nothing in that direction. After the announcement a topic hit with the
   company named still links. A monthly-revenue topic hit also has to name the same month as
   the announcement title.
4. A report that qualifies for several announcements goes to the one with the most evidence
   (shared terms, a topic hit counting as one more, so a topic hit never beats two or more
   shared terms), then a topic hit, then the nearest in time, then the earlier one.

The rule favours precision: a market round-up that merely names the company inside the date
window is not linked.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from statistics import median

from quant_signal.application.news_matching import ALIASES, clean_company_name
from quant_signal.application.publication_time import TAIPEI
from quant_signal.quant.paper_calendar import session_for_order

LINK_BEFORE = timedelta(days=3)
LINK_AFTER = timedelta(days=5)
# Within this many hours either way the two are "同時".
SIMULTANEOUS_HOURS = 1.0
# A publisher time this far after the moment we first held the row is not believable.
FUTURE_TOLERANCE = timedelta(minutes=10)
# A publisher time this far BEFORE the moment we first held the row is kept but marked
# approximate (aggregators re-date old stories; a search row can be days late).
IMPLAUSIBLE_EARLY = timedelta(hours=36)


def company_names(symbol: str, name: str | None) -> tuple[str, ...]:
    """What a headline calls the company: its short name, its code and the news aliases."""
    found = [clean_company_name(name), symbol.split(".")[0]]
    found += [alias for alias, target in ALIASES.items() if target == symbol]
    return tuple(dict.fromkeys(n for n in found if n))


# --- sessions and timestamps ----------------------------------------------------------------


def session_of(moment: datetime) -> date:
    """The trading session an item published at ``moment`` falls into.

    The app's own rule (``paper_calendar.session_for_order``): before the 13:30 close of a
    trading day, that day; from 13:30, or on a day the exchange is closed, the next trading day.
    """
    return session_for_order(moment)[0]


def media_moment(
    published_at: datetime, first_seen_at: datetime
) -> tuple[datetime, str, bool]:
    """``(time used, basis, date_only)`` for a media row.

    The publisher's own time is used when it is believable. It is not when it lies after the
    moment this system first held the row (clock skew or a future-dated feed entry): then the
    first-seen time stands in. A time of exactly 00:00 Taipei is a date without a clock time
    (``date_only``); it is kept, but a lead computed from it is marked approximate.
    """
    if published_at > first_seen_at + FUTURE_TOLERANCE:
        return first_seen_at, "first_seen", False
    local = published_at.astimezone(TAIPEI)
    return published_at, "published", local.time() == time(0, 0)


def taipei_date(moment: datetime) -> date:
    return moment.astimezone(TAIPEI).date()


def date_end(moment: datetime) -> datetime:
    """The end (next 00:00 Taipei) of the Taipei date ``moment`` falls on."""
    return datetime.combine(taipei_date(moment) + timedelta(days=1), time.min, TAIPEI)


def effective_at(at: datetime, date_only: bool) -> datetime:
    """A date-only report may have come out any time that day: its latest possible moment."""
    return date_end(at) if date_only else at


def is_early(published_at: datetime, first_seen_at: datetime) -> bool:
    """The publisher time is implausibly far before the first sighting."""
    return published_at < first_seen_at - IMPLAUSIBLE_EARLY


def lead_hours(official_at: datetime, first_media_at: datetime) -> float:
    """Hours by which the first media report preceded the announcement (negative: followed)."""
    return (official_at - first_media_at).total_seconds() / 3600.0


def lead_label(hours: float) -> str:
    if abs(hours) <= SIMULTANEOUS_HOURS:
        return "simultaneous"
    return "media_first" if hours > 0 else "official_first"


@dataclass(frozen=True)
class Reported:
    """One linked report as ``group_lead`` needs it."""

    at: datetime
    date_only: bool = False
    approximate: bool = False


def group_lead(official_at: datetime, reports: list[Reported]) -> tuple[str, float | None, bool]:
    """``(label, lead hours, approximate)`` of a linked group.

    A date-only report on the announcement's own Taipei date has an unknown order: no lead,
    the label ``same_day``. A date-only report on another day counts from the END of its
    date (the latest it can have been published), and the group is approximate. When a
    same-day date-only report exists and no timed or other-day report clearly precedes the
    announcement, the order is unknown too.
    """
    day = taipei_date(official_at)
    same_day = [r for r in reports if r.date_only and taipei_date(r.at) == day]
    rest = [r for r in reports if r not in same_day]
    if rest:
        first = min(rest, key=lambda r: effective_at(r.at, r.date_only))
        lead = lead_hours(official_at, effective_at(first.at, first.date_only))
        if lead > SIMULTANEOUS_HOURS or not same_day:
            return lead_label(lead), lead, first.date_only or first.approximate
    return "same_day", None, True


def median_lead(values: list[float]) -> float | None:
    return round(float(median(values)), 1) if values else None


# --- topics and terms ------------------------------------------------------------------------

# topic -> a pattern for the words a media headline uses for it. The topic of an announcement
# is the classifier category when that is specific, else the first of the extra title rules
# below that matches. Words that appear in any market commentary (訂單, 合作, 總經理, 目標價,
# a bare 營收) are left out.
TOPICS: dict[str, re.Pattern[str]] = {
    name: re.compile(pattern)
    for name, pattern in {
        "dividend": "股利|配息|股息|配股|除息|除權",
        "buyback": "庫藏股|買回",
        "capital_increase": "增資|可轉債|可轉換公司債|私募|現增|發行新股|募資",
        "m_and_a": "併購|購併|收購|合併|入股|股份轉換",
        "litigation": "訴訟|判決|裁罰|罰鍰|起訴|偵辦|檢調|羈押|勝訴|敗訴|提告",
        "executive_change": "換將|異動|接任|請辭|卸任|辭任|新任|解任|任命|退休",
        "guidance": "財測|財務預測|營運展望|營運指引",
        "major_contract": "簽約|合約|標案|得標|決標|策略聯盟|簽署",
        "clarification": "澄清|傳聞|不實",
        "investor_conference": "法說|法人說明會",
        # the company attends someone else's conference: the report has to say so too
        "conference_guest": (
            "(?:受邀|參加|參與).{0,24}(?:法說|說明會)|(?:法說|說明會).{0,8}(?:受邀|參加)"
        ),
        "monthly_revenue": r"\d{1,2}月(?:份)?(?:自結)?(?:合併)?營收|月營收",
        "earnings": "財報|財務報告|獲利|EPS|每股盈餘|稅後純益|季報|前[一二三四\\d]季",
    }.items()
}
# Announcements the classifier files under "other" that still have a topic.
_EXTRA_TOPIC_TITLE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("conference_guest", re.compile("(?:受邀|參加|參與).{0,24}(?:說明會|法說)")),
    ("investor_conference", re.compile("法人說明會|法說|說明會")),
    ("monthly_revenue", re.compile("月份.*營收|月.*營收")),
    ("earnings", re.compile("財務報告|財務報表|財報|營運報告|營業報告|盈餘")),
)

# Words stripped from an announcement title before looking for distinctive terms.
_BOILERPLATE = re.compile(
    "|".join(
        [
            "股份有限公司", "有限公司", "股份有限", "股東常會", "股東會", "背書保證",
            "資金貸與", "精密工業", "股份", "本公司", "子公司", "孫公司", "重要子公司", "公司",
            "代為", "代子", "公告", "董事會", "董事長", "決議", "通過", "相關", "事宜", "訊息",
            "說明", "舉辦", "召開", "辦理", "取得", "處分", "資產", "設備", "營業", "使用", "供",
            "關係人", "非關係人", "公開", "資訊", "投資人", "受邀", "參加", "主辦", "合辦", "日期",
            "期間", "年度", "第一次", "第二次", "第三次", "第四次", "第一季", "第二季", "第三季",
            "第四季", "合併", "財務報告", "財務報表", "證券交易所", "證券期貨局",
            "金融監督管理委員會",
            "業經", "以利", "區別", "瞭解", "標準", "近期", "達", "之", "及", "暨", "與", "於",
            "營運概況", "新臺幣", "新台幣", "普通股", "股票", "每股", "金額", "民國", "線上",
            "法人說明會",
            "投資論壇", "台灣", "臺灣", "中華民國", "海外", "國內", "無擔保", "第", "次", "案",
        ]
    )
)
_CJK_RUN = re.compile(r"[㐀-䶿一-鿿]{4,}")
_LATIN_WORD = re.compile(r"[A-Za-z]{4,}")
_GENERIC_LATIN = frozenset(
    "limited corporation corp international company group holding holdings technology "
    "technologies taiwan electronics industrial industries semiconductor investment".split()
)
MAX_SHARED_TERMS = 3


def event_topic(title: str, category: str | None) -> str | None:
    """The topic of an announcement: its classifier category when specific, else a title rule."""
    if category and category in TOPICS:
        return category
    text = unicodedata.normalize("NFKC", title or "")
    for topic, pattern in _EXTRA_TOPIC_TITLE:
        if pattern.search(text):
            return topic
    return None


def title_terms(title: str, names: tuple[str, ...] = ()) -> frozenset[str]:
    """Distinctive terms of an announcement title: 4-character shingles of its Chinese runs
    (after dropping boilerplate and anything that contains the company's own name) and
    Latin words of four letters or more that are not generic."""
    text = unicodedata.normalize("NFKC", title or "")
    # the company's own legal name ("<short name>…股份有限公司") is not a distinctive term
    for name in names:
        if name and not name.isascii():
            text = re.sub(re.escape(name) + r"[㐀-䶿一-鿿]{0,6}?(?:股份)?有限公司", " ", text)
    terms: set[str] = set()
    for word in _LATIN_WORD.findall(text):
        if word.lower() not in _GENERIC_LATIN:
            terms.add(word.lower())
    stripped = _BOILERPLATE.sub(" ", text)
    for run in _CJK_RUN.findall(stripped):
        for index in range(len(run) - 3):
            shingle = run[index : index + 4]
            if not any(name and name in shingle for name in names):
                terms.add(shingle)
    return frozenset(terms)


def headline_terms_hit(headline: str, terms: frozenset[str]) -> list[str]:
    text = unicodedata.normalize("NFKC", headline or "")
    lowered = text.lower()
    return sorted(t for t in terms if t in text or t in lowered)


# Round-ups, ETF holdings lists and market diaries name many companies; a word in one says
# nothing about this company's announcement, so such a headline is never linked.
_ROUNDUP = re.compile(r"ETF|\b00\d{2,4}[A-Z]?\b|一覽|名單|盤點|懶人包|晨訊|早知道|行事曆")


def is_roundup(headline: str) -> bool:
    return _ROUNDUP.search(unicodedata.normalize("NFKC", headline or "")) is not None


_TITLE_MONTH = re.compile(r"(?<!\d)(1[0-2]|[1-9])月")


def _month_of(title: str) -> int | None:
    found = _TITLE_MONTH.search(unicodedata.normalize("NFKC", title or ""))
    return int(found.group(1)) if found else None


def topic_hit(
    headline: str, topic: str | None, names: tuple[str, ...] = (), title: str = ""
) -> bool:
    """The headline uses a word of ``topic`` and names the company. For monthly revenue it
    also has to name the month the announcement's ``title`` is about (last month's revenue
    story is not this month's announcement)."""
    if topic is None:
        return False
    text = unicodedata.normalize("NFKC", headline or "")
    if names and not any(name and name in text for name in names):
        return False
    if topic == "monthly_revenue":
        month = _month_of(title)
        if month is None or re.search(rf"(?<!\d){month}月", text) is None:
            return False
    return TOPICS[topic].search(text) is not None


# --- linking -------------------------------------------------------------------------------


@dataclass(frozen=True)
class OfficialItem:
    key: str
    at: datetime
    title: str
    category: str | None
    linkable: bool = True


@dataclass(frozen=True)
class MediaItem:
    key: str
    at: datetime
    headline: str
    date_only: bool = False


@dataclass
class Link:
    official_key: str
    media_keys: list[str] = field(default_factory=list)
    # media key -> (topic hit, shared terms) behind the link, for inspection and tests
    evidence: dict[str, tuple[bool, list[str]]] = field(default_factory=dict)


def _came_before(report: MediaItem, item: OfficialItem) -> bool:
    """The report came out more than the simultaneous tolerance before the announcement.

    A date-only report on the announcement's own date has an unknown order: not "before".
    """
    if report.date_only and taipei_date(report.at) == taipei_date(item.at):
        return False
    moment = effective_at(report.at, report.date_only)
    return moment < item.at - timedelta(hours=SIMULTANEOUS_HOURS)


def link_media(
    officials: list[OfficialItem],
    media: list[MediaItem],
    names: tuple[str, ...] = (),
) -> tuple[list[Link], list[str]]:
    """Group one stock's media items under its announcements. ``names`` are the company's
    short name, code and aliases: a headline must name the company to link by topic alone.

    Returns ``(links, unlinked media keys)``. Every announcement that is ``linkable`` gets a
    ``Link`` (possibly with no media); each media item joins at most one.
    """
    prepared = [
        (item, event_topic(item.title, item.category), title_terms(item.title, names))
        for item in officials
        if item.linkable
    ]
    links = {item.key: Link(item.key) for item, _, _ in prepared}
    unlinked: list[str] = []
    for report in sorted(media, key=lambda m: (m.at, m.key)):
        if is_roundup(report.headline):
            unlinked.append(report.key)
            continue
        best: tuple[tuple[float, ...], str, bool, list[str]] | None = None
        for item, topic, terms in prepared:
            if not item.at - LINK_BEFORE <= report.at <= item.at + LINK_AFTER:
                continue
            topical = topic_hit(report.headline, topic, names, item.title)
            shared = headline_terms_hit(report.headline, terms)
            if not topical and not shared:
                continue
            if _came_before(report, item) and not shared:
                continue  # a topic word alone says nothing about an earlier report
            strength = min(len(shared), MAX_SHARED_TERMS) + int(topical)
            gap = abs((report.at - item.at).total_seconds())
            rank = (-strength, -int(topical), gap, item.at.timestamp())
            if best is None or rank < best[0]:
                best = (rank, item.key, topical, shared)
        if best is None:
            unlinked.append(report.key)
            continue
        link = links[best[1]]
        link.media_keys.append(report.key)
        link.evidence[report.key] = (best[2], best[3])
    return list(links.values()), unlinked
