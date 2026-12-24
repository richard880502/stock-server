"""Whole-universe headline matching: precision on the real ~2,000 listed names, and speed."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from quant_signal.application.news_matching import (
    NameIndex,
    display_headline,
    match_symbols,
    source_key,
)

UNIVERSE = json.loads(
    (Path(__file__).parent / "fixtures" / "news" / "universe_names.json").read_text("utf-8")
)
ETFS = {"0050.TW": "元大台灣50", "00878.TW": "國泰永續高股息", "00940.TW": "元大台灣價值高息"}


@pytest.fixture(scope="module")
def index() -> NameIndex:
    return NameIndex({**UNIVERSE, **ETFS})


def matched(index: NameIndex, headline: str) -> list[str]:
    return index.match(headline)


def test_the_universe_fixture_is_the_real_listed_set() -> None:
    assert (
        len(UNIVERSE) > 1900 and UNIVERSE["2330.TW"] == "台積電" and UNIVERSE["2454.TW"] == "聯發科"
    )


def test_plain_company_names_and_codes(index) -> None:
    assert matched(index, "台積電法說會釋出樂觀展望") == ["2330.TW"]
    assert matched(index, "外資賣超 2317 逾三千張") == ["2317.TW"]
    assert matched(index, "代號2454的聯發科") == ["2454.TW"]
    assert matched(index, "2603長榮 股價") == ["2603.TW"]
    assert matched(index, "元大台灣50 0050 受益人數") == ["0050.TW"]
    assert matched(index, "00878 殖利率創高") == ["00878.TW"]


def test_two_character_ordinary_words_need_a_finance_context(index) -> None:
    # 大同 (2371), 全家 (5903), 長榮 (2603), 中華 (2204) are also everyday words.
    assert matched(index, "大同機器人新品上市") == []
    assert matched(index, "全家便利商店推出新品") == []
    assert matched(index, "大成長榮聯手") == []
    assert matched(index, "擴大成長動能") == []
    assert matched(index, "大同法說會公布營收") == ["2371.TW"]
    assert matched(index, "全家 股價大漲") == ["5903.TWO"]
    assert matched(index, "外資加碼大同") == ["2371.TW"]


def test_distinctive_short_names_match_anywhere(index) -> None:
    assert matched(index, "鴻海集團宣布新廠") == ["2317.TW"]
    assert matched(index, "台塑集團董事長出席活動") == ["1301.TW"]
    assert matched(index, "聯電擴產 華碩推新機") == ["2303.TW", "2357.TW"]


def test_longer_names_consume_their_text_before_a_prefix_can_claim_it(index) -> None:
    assert matched(index, "聯發科攜手Google推進TPU") == ["2454.TW"]  # not 聯發 (1459)
    assert matched(index, "聯發 營收創高") == ["1459.TW"]
    assert matched(index, "台塑化股價創高") == ["6505.TW"]  # not 台塑 (1301)
    assert matched(index, "長榮航 開通新航線") == ["2618.TW"]  # not 長榮 (2603)
    assert matched(index, "中華電信 5G") == ["2412.TW"]  # not 中華 (2204)
    assert matched(index, "統一超商新店") == ["2912.TW"]


def test_codes_inside_unrelated_numbers_are_not_codes(index) -> None:
    for text in (
        "成交2330張",
        "1,234元 2330億",
        "2025-2330年",
        "股價漲幅達2002%",
        "台股站上 23300 點",
        "今彩539第115288期 開獎",
        "匯率 1.2330",
        "上看2330元",
        "2330~2400 區間震盪",
    ):
        assert matched(index, text) == [], text


def test_an_article_naming_five_companies_yields_five_in_order_of_mention(index) -> None:
    found = matched(index, "鴻海、台積電、聯發科、廣達、緯創齊漲")
    assert found == ["2317.TW", "2330.TW", "2454.TW", "2382.TW", "3231.TW"]
    roundup = matched(index, "國泰金、富邦金、中信金、玉山金、兆豐金、第一金齊揚")
    assert len(roundup) == 6  # the matcher reports all; the ingest caps them at five


def test_media_names_around_the_headline_are_ignored(index) -> None:
    assert matched(index, "台積電擴產 - 經濟日報") == ["2330.TW"]
    assert matched(index, "鉅亨：外資買超台積電") == ["2330.TW"]
    # "自由時報" must not be read as a company just because it ends a headline
    assert matched(index, "法國經濟較預期更嚴峻 - 自由時報") == []


def test_market_wide_headlines_match_nothing(index) -> None:
    for text in (
        "美股收盤》道瓊漲591點",
        "今彩539第115288期 頭獎槓龜",
        "廢除非核家園公投通過 經部：核電議題依3原則審慎推動",
        "聯準會12月9日決議升息",
    ):
        assert matched(index, text) == [], text


def test_wrapper_agrees_with_the_index_and_honours_scope(index) -> None:
    names = {"2330.TW": "台積電", "2317.TW": "鴻海"}
    assert match_symbols("鴻海與台積電", names) == ["2317.TW", "2330.TW"]
    assert match_symbols("鴻海與台積電", names, scope={"2330.TW"}) == ["2330.TW"]


def test_matching_the_whole_universe_is_cheap(index) -> None:
    headlines = [
        "台積電法說會釋出樂觀展望",
        "外資賣超 2317 逾三千張",
        "美股收盤》道瓊漲591點 台積電ADR升逾3％",
        "光通訊3黑馬誰最吃香？聯亞、環宇-KY、全新同步迎擴產潮",
        "廢除非核家園公投通過 經部：核電議題依3原則審慎推動",
    ] * 400
    started = time.perf_counter()
    for headline in headlines:
        index.match(headline)
    per_headline_ms = (time.perf_counter() - started) / len(headlines) * 1000
    build_started = time.perf_counter()
    NameIndex({**UNIVERSE, **ETFS})
    build_ms = (time.perf_counter() - build_started) * 1000
    # measured ~0.02 ms per headline and ~3 ms to build; bounds are 50x looser than that
    assert per_headline_ms < 1.0 and build_ms < 200


def test_source_key_unifies_an_outlet_seen_through_google_and_its_feed() -> None:
    assert source_key("rss:cna.com.tw", "台積電漲") == "rss:cna.com.tw"
    assert source_key("google_news_rss", "台積電法說會優於預期 - 中央社") == "rss:cna.com.tw"
    assert source_key("google_news_rss", "台積電法說會 - 自由時報") == "rss:news.ltn.com.tw"
    assert source_key("google_news_rss", "台積電法說會 - 經濟日報") == "gn:經濟日報"
    assert source_key("google_news_rss", "台積電法說會") == "google_news_rss"


# --- reviewed false positives and misses ---------------------------------------------------------

LETTERED = {
    "00632R.TW": "元大台灣50反1",
    "00679B.TWO": "元大美債20年",
    "00631L.TW": "元大台灣50正2",
}


@pytest.fixture(scope="module")
def full_index() -> NameIndex:
    return NameIndex({**UNIVERSE, **ETFS, **LETTERED})


@pytest.mark.parametrize(
    ("headline", "expected"),
    [
        # a company's full name beats the shorter listed name it contains
        ("台塑石化麥寮廠", ["6505.TW"]),
        ("中鋼碳素營收", ["1723.TW"]),
        ("中鋼結構得標", ["2013.TW"]),
        ("裕隆日產新車熱賣", ["2227.TW"]),
        ("長榮海運漲停", ["2603.TW"]),
        ("長榮航空 開航", ["2618.TW"]),
        ("長榮鋼鐵 擴廠", ["2211.TW"]),
        # the short forms themselves still work
        ("台塑集團董事長出席活動", ["1301.TW"]),
        ("中鋼盤價調升", ["2002.TW"]),
        ("裕隆 股價", ["2201.TW"]),
        # curated distinctive names that were not listed names and matched nothing
        ("光寶擴產", ["2301.TW"]),
        ("台達宣布擴產", ["2308.TW"]),
        ("台達化 營收", ["1309.TW"]),
        # innovation-board names carry a -創 tag in the listing
        ("華德動能營收", ["2237.TW"]),
    ],
)
def test_longest_name_or_alias_wins(full_index, headline, expected) -> None:
    assert full_index.match(headline) == expected


@pytest.mark.parametrize(
    "headline",
    ["第2330期", "2330期開獎", "第2317屆", "2454號", "2330次", "大樂透第2330期 頭獎"],
)
def test_ordinal_neighbours_rule_out_a_bare_code(full_index, headline) -> None:
    assert full_index.match(headline) == []


def test_lettered_etf_codes_and_names_with_digits(full_index) -> None:
    assert full_index.match("00632R 成交爆量") == ["00632R.TW"]
    assert full_index.match("00679B配息") == ["00679B.TWO"]
    assert full_index.match("00631L大漲") == ["00631L.TW"]
    assert full_index.match("元大台灣50 受益人創高") == ["0050.TW"]
    assert full_index.match("元大台灣50反1 成交") == ["00632R.TW"]  # the longer name wins
    assert full_index.match("元大台灣500 指數") == []  # not the 50 ETF
    assert full_index.match("2330ADR 夜盤") == ["2330.TW"]  # a letter word is not a code suffix


def test_a_lettered_code_outside_the_index_falls_back_to_the_digits(full_index) -> None:
    assert full_index.match("2330R 測試") == ["2330.TW"]


@pytest.mark.parametrize(
    ("title", "source", "shown"),
    [
        ("台積電營收創同期新高 - Yahoo新聞", "google_news_rss", "台積電營收創同期新高"),
        ("研華發重訊證實資安事件 - 品傳媒", "品傳媒", "研華發重訊證實資安事件"),
        ("研華發重訊證實資安事件｜品傳媒", "品傳媒", "研華發重訊證實資安事件"),
        ("台積電營收創同期新高 - 經濟日報 - Google 新聞", "x", "台積電營收創同期新高"),
        # The second half of a real headline stays, and so does a title too short to cut.
        ("美股四大指數收黑 - 道瓊跌 300 點", "rss:cna.com.tw", "美股四大指數收黑 - 道瓊跌 300 點"),
        ("研華 - 工業電腦龍頭 - 經濟日報", "x", "研華 - 工業電腦龍頭"),
        ("研華 - 布局工業物聯網", "x", "研華 - 布局工業物聯網"),
        # Half a headline that ends like a media name is no media name.
        *(
            (title, "rss:cna.com.tw", title)
            for title in (
                "聯發科攻車用市場-攜手輝達打造AI平台",
                "長榮海運Q3財報-每股賺12元優於去年財報",
                "緯穎衝AI伺服器-搶攻雲端平台",
                "中華電攜SpaceX-布局低軌衛星通訊網",
                "富邦金11月自結獲利-年增兩成 創同期新高月報",
                "聯發科攻車用市場 - 攜手輝達打造AI平台",
                "AI伺服器熱 外資點名世芯-KY受惠雲端平台",
            )
        ),
        ("台積電財報不如預期 - 衝擊股市", "searxng", "台積電財報不如預期 - 衝擊股市"),
        # Google adds the outlet to every title, whatever its name.
        *(
            (f"{title} - {outlet}", "google_news_rss", title)
            for title, outlet in (
                ("ASIC需求暢旺 法人看好世芯-KY下季財報", "工商時報"),
                ("聯發科攻車用市場 - 攜手輝達打造AI平台", "經濟日報"),
                ("台積電營收創同期新高", "Yahoo奇摩股市"),
                ("台積電營收創同期新高", "風傳媒"),
                ("台積電營收創同期新高", "中央社 CNA"),
                ("處置股再添3檔", "中時新聞網"),
            )
        ),
        ("台積電營收創同期新高 | Anue鉅亨", "searxng", "台積電營收創同期新高"),
        ("台積電營收創同期新高－經濟日報", "searxng", "台積電營收創同期新高"),
        ("台積電營收創同期新高 - ETtoday新聞雲", "searxng", "台積電營收創同期新高"),
        ("公司請投資人留意重大訊息", "x", "公司請投資人留意重大訊息"),
        ("請假風波落幕，工廠復工", "x", "請假風波落幕，工廠復工"),
    ],
)
def test_a_quoted_headline_loses_only_its_media_name(title, source, shown) -> None:
    assert display_headline(title, source) == shown


@pytest.mark.parametrize(
    "title",
    [
        "請告訴我研華遭網路攻擊以及駭客聲稱竊取1tb資料的最新消息。研華發重訊證實資安事件 "
        "稱未影響營運 - 品傳媒",
        "「請幫我整理今天的重點",
        " 請提供台積電的新聞摘要",
        "請整理三大法人動向",
        "請摘要以下內容",
        "",
    ],
)
def test_a_title_that_is_a_request_is_not_quoted(title) -> None:
    assert display_headline(title, "google_news_rss") is None
