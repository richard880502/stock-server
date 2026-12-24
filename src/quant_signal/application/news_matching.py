"""Text helpers for the news pipeline: headline dedupe keys and symbol matching.

Pure functions, no I/O, so the false-positive cases can be unit-tested directly.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

CJK = "㐀-䶿一-鿿"
_CJK_CHAR = re.compile(f"[{CJK}]")
_CJK_RUN = re.compile(f"^[{CJK}]{{2,}}$")

_MEDIA_WORDS = (
    "新聞網|新聞|日報|時報|晚報|週刊|周刊|雜誌|電子報|財經|經濟|工商|鉅亨|Yahoo|雅虎|"
    "ETtoday|MoneyDJ|Google|頻道|報導|網|報|台"
)
# " - 經濟日報" / "｜中天新聞" / "-聯合新聞網": a trailing media name.
_SUFFIX_SPACED = re.compile(r"\s+[-–—|｜]\s+[^-–—|｜]{1,30}$")
_SUFFIX_PIPE = re.compile(r"\s*[|｜]\s*[^-–—|｜]{1,30}$")
_SUFFIX_DASH_MEDIA = re.compile(rf"\s*[-–—]\s*[^-–—|｜]{{0,28}}(?:{_MEDIA_WORDS})$")
# "中天新聞：大盤震盪": a leading media name.
_PREFIX_MEDIA = re.compile(rf"^[^\s:：]{{0,12}}(?:{_MEDIA_WORDS})\s*[:：]\s*")

# Zero-width, bidi and other invisible controls; they hide text from a human reader.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁩﻿]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")

# Units that follow a bare number that is a quantity, not a stock code; 期/屆/號/次 make it an
# ordinal ("第2330期", "2330號"), as does a 第 before it.
_CODE_BAD_NEXT = "張檔倍季%點元億萬年月日期屆號次"
_CODE_BAD_PREV = "$第"
_RANGE_CHARS = "/~"

# Two-character names are ordinary words ("大成", "中華"); they need extra evidence.
_FINANCE_AFTER = (
    "營收",
    "股價",
    "法說",
    "財報",
    "獲利",
    "訂單",
    "漲停",
    "跌停",
    "漲",
    "跌",
    "股票",
    "配息",
    "配股",
    "除息",
    "財測",
    "公告",
    "擴產",
    "董事",
    "(",
    "（",
)
_VERB_BEFORE = (
    "看好",
    "看壞",
    "加碼",
    "減碼",
    "買超",
    "賣超",
    "外資",
    "投信",
    "自營",
    "法人",
    "調升",
    "調降",
    "偏多",
    "偏空",
    "及",
    "與",
    "和",
    "跟",
    "、",
)

# Two-character company names that are not ordinary words, so they match anywhere without the
# finance-context test above (鴻海 never means anything else; 大同, 全家 or 長榮 can). A short,
# curated list: a name missing here is only matched in context, never wrongly.
DISTINCTIVE_SHORT_NAMES = frozenset(
    "鴻海 聯電 友達 群創 緯創 仁寶 華碩 宏碁 廣達 神達 技嘉 微星 瑞昱 聯詠 台塑 台泥 亞泥 中鋼 "
    "國巨 裕隆 研華 和碩 欣興 景碩 健鼎 奇鋐 雙鴻 緯穎 世芯 聯茂 嘉晶 穩懋 矽力 矽創 旺宏 萬海 "
    "威剛 "
    "華擎 光寶 台達".split()
)

# Names headlines use for a company that are not its listed short name, mapped to the symbol.
# Matching is longest-first over listed names and aliases together, so a company's full name
# here always beats a shorter listed name it contains (台塑石化 is 台塑化, not 台塑; 中鋼碳素 is
# 中碳, not 中鋼; 長榮海運 is 長榮 even outside a finance context).
ALIASES: dict[str, str] = {
    "台積": "2330.TW",
    "台塑石化": "6505.TW",
    "中鋼碳素": "1723.TW",
    "中鋼結構": "2013.TW",
    "裕隆日產": "2227.TW",
    "長榮海運": "2603.TW",
    "長榮航空": "2618.TW",
    "長榮鋼鐵": "2211.TW",
    # in DISTINCTIVE_SHORT_NAMES but not a listed short name (光寶科, 台達電): without an alias
    # they matched nothing; 台達化 (1309) is longer and still wins its own text
    "光寶": "2301.TW",
    "台達": "2308.TW",
}

# A name may carry digits or Latin letters (元大台灣50, 大鵬科CLMX) as long as it has two
# Chinese characters; names that are Latin only (TPK, GIS) are too ambiguous to match as text.
_NAME_OK = re.compile(f"^(?=(?:[^{CJK}]*[{CJK}]){{2}})[{CJK}A-Za-z0-9&]+$")
_NAME_SUFFIX = re.compile(r"-?KY創?$|-創$")


def clean_company_name(raw: str | None) -> str:
    """A listed short name as text would write it: NFKC, no ``*``, no -KY / -創 board tags."""
    name = unicodedata.normalize("NFKC", raw or "").strip().replace("*", "")
    return _NAME_SUFFIX.sub("", name).strip()


def clean_text(text: str, *, limit: int | None = None) -> str:
    """Strip invisible/control characters and collapse whitespace; optionally truncate."""
    text = _INVISIBLE.sub("", text)
    text = _CONTROL.sub(" ", text)
    text = " ".join(text.split())
    if limit is not None and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def strip_media(headline: str) -> str:
    """Drop a trailing " - 媒體" / "｜媒體" suffix and a leading "媒體：" prefix."""
    text = unicodedata.normalize("NFKC", headline).strip()
    previous = None
    while previous != text:  # "標題 - 媒體 - Google 新聞"
        previous = text
        for pattern in (_SUFFIX_SPACED, _SUFFIX_PIPE, _SUFFIX_DASH_MEDIA):
            text = pattern.sub("", text)
        text = _PREFIX_MEDIA.sub("", text)
    return text


# A title that opens by telling its reader (or a model) what to write is not a headline.
_REQUEST_LEAD = re.compile(r"^[\s「『“\"'《【\[(（]*請(?:告訴我|幫我|提供|整理|摘要)")
_LAST_PART = re.compile(r"\s*[-–—－|｜]\s*([^-–—－|｜]+)$")
# Google News prints every title as "標題 - 媒體", whatever the outlet is called.
_GOOGLE_TAIL = re.compile(r"\s+-\s+[^-–—－|｜]{1,30}$")
# A whole media name, not merely something that ends like one ("布局低軌衛星通訊網").
_MEDIA_NAME = re.compile(
    rf"^(?:[a-z][a-z0-9.]*\s?)?[{CJK}]{{0,4}}(?:新聞網|新聞雲|財經雲|新聞|日報|時報|晚報|新報|週刊|周刊|"
    r"雜誌|電子報|理財網|投資網|鉅亨網?|傳媒|通訊社|中央社|財經)(?:\s?[a-z][a-z0-9. ]*)?$"
    r"|^[a-z0-9-]+(?:\.[a-z]{2,})+$"
)
_MEDIA_NAMES = frozenset(
    "yahoo奇摩股市|yahoo股市|yahoo奇摩|moneydj|ettoday|聯合報|數位時代|商周|財訊|digitimes|"
    "line today|msn|cmoney".split("|")
)


def display_headline(headline: str, source: str) -> str | None:
    """A stored title as it may be quoted: without the media name at its end, or None when the
    title opens with a request (such an item is skipped, not trimmed).

    Only an ending that is the item's own ``source`` or a whole media name goes, unlike
    ``strip_media``, which is for matching and also drops the second half of real headlines
    ("美股收黑 - 道瓊跌 300 點")."""
    text = clean_text(headline)
    if not text or _REQUEST_LEAD.match(unicodedata.normalize("NFKC", text)):
        return None
    if source == "google_news_rss":
        text = _GOOGLE_TAIL.sub("", text) or text
    own = unicodedata.normalize("NFKC", source).strip().casefold()
    while True:
        last = _LAST_PART.search(text)
        if last is None or last.start() == 0:
            return text
        name = unicodedata.normalize("NFKC", last.group(1)).strip().casefold()
        if name != own and name not in _MEDIA_NAMES and not _MEDIA_NAME.search(name):
            return text
        text = text[: last.start()].rstrip()


def headline_key(headline: str) -> str:
    """Normalized form of a headline: no media name, punctuation or whitespace."""
    text = strip_media(clean_text(headline))
    return "".join(ch for ch in text.casefold() if unicodedata.category(ch)[0] in "LN")


def headline_hash(headline: str) -> str:
    return hashlib.sha1(headline_key(headline).encode()).hexdigest()


_CODE_TOKEN = re.compile(r"(?<![\d.])(\d{4,6})([A-Za-z]?)(?!\d|\.\d)")
_CODE_SHAPE = re.compile(r"^\d{4,6}[A-Z]?$")


def _ascii_alnum(char: str) -> str:
    """``"d"`` for an ASCII digit, ``"a"`` for an ASCII letter, ``""`` otherwise."""
    if char.isascii() and char.isdigit():
        return "d"
    if char.isascii() and char.isalpha():
        return "a"
    return ""


def _code_ok(text: str, start: int, end: int) -> bool:
    """Is the digit run ``text[start:end]`` a stock code rather than a quantity or a range?"""
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    after2 = text[end + 1] if end + 1 < len(text) else ""
    spaced = text[end:].lstrip()
    unit = spaced[:1]  # "2002 張": a unit may follow after spaces
    if (after and after in _RANGE_CHARS) or (before and before in _RANGE_CHARS):
        return False
    if after == "-" and after2.isdigit():  # "2025-2027年"
        return False
    if before == "-" and start > 1 and text[start - 2].isdigit():
        return False
    if unit and unit in _CODE_BAD_NEXT:
        return False
    if unit == "股" and spaced[1:2] not in ("價", "票"):
        return False
    return not (before and before in _CODE_BAD_PREV)


def _code_hit(text: str, code: str) -> bool:
    pattern = re.compile(rf"(?<![\d.]){re.escape(code)}(?!\d|\.\d)")
    return any(_code_ok(text, m.start(), m.end()) for m in pattern.finditer(text))


def _is_cjk(char: str) -> bool:
    return bool(char) and bool(_CJK_CHAR.match(char))


def _short_name_ok(text: str, begin: int, end: int, code_present: bool) -> bool:
    """Is this two-character name really the company? Rule-based, deliberately strict."""
    if code_present:
        return True
    left, right = text[:begin], text[end:]
    if not _is_cjk(left[-1:]) and not _is_cjk(right[:1]):
        return True  # delimited on both sides
    if right.startswith(_FINANCE_AFTER):
        return True
    return left.endswith(_VERB_BEFORE)


class NameIndex:
    """Alias table of the listed universe, built once and reused for every headline.

    ``names`` maps *every* listed symbol (``2330.TW``) to its Chinese name. Building it is
    the expensive part (~2,300 names); matching one headline is a single pass over the digit
    runs for codes plus one ``str.find`` per name, longest name first, so "聯發科" is consumed
    before "聯發" can claim it and "中華電" before "中華".
    """

    def __init__(self, names: dict[str, str], *, aliases: dict[str, str] | None = None) -> None:
        self.symbols = frozenset(names)
        self._codes: dict[str, list[str]] = {}
        for symbol in names:
            code = symbol.split(".")[0].upper()
            if _CODE_SHAPE.match(code):  # 2330, 00878, 00632R
                self._codes.setdefault(code, []).append(symbol)
        by_name: dict[str, list[str]] = {}
        for symbol, raw_name in names.items():
            name = clean_company_name(raw_name)
            if _CJK_RUN.match(name) or _NAME_OK.match(name):
                by_name.setdefault(name, []).append(symbol)
        for alias, symbol in (ALIASES if aliases is None else aliases).items():
            by_name.setdefault(alias, [])
            if symbol not in by_name[alias]:
                by_name[alias].append(symbol)
        self._by_name = by_name
        self._ordered = sorted(by_name, key=len, reverse=True)

    def match(self, headline: str, *, scope: set[str] | None = None) -> list[str]:
        """Symbols (within ``scope``) the headline is about, in order of first mention."""
        text = unicodedata.normalize("NFKC", strip_media(headline))
        position: dict[str, int] = {}
        code_present: set[str] = set()
        for token in _CODE_TOKEN.finditer(text):
            digits, letter = token.group(1), token.group(2)
            symbols = None
            end = token.start() + len(digits)
            # 00632R: a lettered ETF code, unless the letter starts a word ("2330ADR")
            if letter and not _ascii_alnum(text[token.end() : token.end() + 1]):
                symbols = self._codes.get(digits + letter.upper())
                if symbols:
                    end = token.end()
            if not symbols:
                symbols = self._codes.get(digits)
            if symbols and _code_ok(text, token.start(), end):
                for symbol in symbols:
                    code_present.add(symbol)
                    position.setdefault(symbol, token.start())
        masked = text
        for name in self._ordered:
            if name not in masked:
                continue
            symbols = self._by_name[name]
            start = 0
            while (index := masked.find(name, start)) >= 0:
                end = index + len(name)
                start = end
                # 元大台灣50 inside 元大台灣500, CLMX inside CLMXA: not this name
                tail, head = _ascii_alnum(name[-1]), _ascii_alnum(name[0])
                if (tail and _ascii_alnum(text[end : end + 1]) == tail) or (
                    head and index > 0 and _ascii_alnum(text[index - 1]) == head
                ):
                    continue
                if (
                    len(name) == 2
                    and name not in DISTINCTIVE_SHORT_NAMES
                    and not _short_name_ok(
                        text, index, end, any(symbol in code_present for symbol in symbols)
                    )
                ):
                    continue
                for symbol in symbols:
                    position.setdefault(symbol, index)
                masked = masked[:index] + "\0" * len(name) + masked[end:]
        wanted = scope if scope is not None else self.symbols
        return sorted((s for s in position if s in wanted), key=lambda s: (position[s], s))


def match_symbols(
    headline: str,
    names: dict[str, str],
    *,
    scope: set[str] | None = None,
    aliases: dict[str, str] | None = None,
) -> list[str]:
    """Symbols (within ``scope``) a headline is about, by stock code or company name.

    Convenience wrapper that builds a :class:`NameIndex` per call; loops over many
    headlines should build the index once. Codes need digit boundaries and are rejected
    beside units or inside ranges. Names of three or more characters match as substrings;
    two-character names need a stock code, delimiters, a finance word or a trading verb next
    to them. The media name around a headline is ignored. Returned sorted by symbol.
    """
    return sorted(NameIndex(names, aliases=aliases).match(headline, scope=scope))


_PUBLISHER_TAIL = re.compile(r"\s[-–—|｜]\s*([^-–—|｜]{1,20})$")
# Publisher names as Google News prints them, mapped to the feed source of the same outlet,
# so one outlet seen through both paths is one source, not two.
_PUBLISHER_FEED_SOURCE = (
    ("中央社", "rss:cna.com.tw"),
    ("自由時報", "rss:news.ltn.com.tw"),
    ("自由財經", "rss:news.ltn.com.tw"),
    ("Yahoo", "rss:tw.yahoo.com"),
)


def source_key(source: str, headline: str) -> str:
    """Publisher identity of a stored row, for counting distinct sources.

    Feed rows already carry one (``rss:host``). Google News search rows all say
    ``google_news_rss`` but print the outlet after the title ("… - 經濟日報"), which is the
    real source; a known outlet maps onto its feed source.
    """
    if source != "google_news_rss":
        return source
    match = _PUBLISHER_TAIL.search(unicodedata.normalize("NFKC", clean_text(headline)))
    if match is None:
        return source
    name = match.group(1).strip()
    for needle, feed_source in _PUBLISHER_FEED_SOURCE:
        if needle in name:
            return feed_source
    return f"gn:{name}"
