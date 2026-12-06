"""Pure rules of the announcement-and-coverage timeline: sessions, timestamps, linking, lead
labels and the price windows."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from quant_signal.application.timeline_linking import (
    MediaItem,
    OfficialItem,
    Reported,
    company_names,
    event_topic,
    group_lead,
    is_early,
    lead_hours,
    lead_label,
    link_media,
    media_moment,
    median_lead,
    session_of,
    title_terms,
)
from quant_signal.application.timeline_price import (
    group_price,
    pre_move,
    stock_returns,
    window_move,
)

TAIPEI = ZoneInfo("Asia/Taipei")


def taipei(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=TAIPEI)


# --- sessions -------------------------------------------------------------------------------


def test_an_item_before_the_close_belongs_to_that_day_and_after_it_to_the_next() -> None:
    wednesday = date(2026, 12, 2)
    assert session_of(taipei(wednesday, 7, 0)) == wednesday  # pre-open
    assert session_of(taipei(wednesday, 9, 0)) == wednesday
    assert session_of(taipei(wednesday, 13, 29, 59)) == wednesday
    assert session_of(taipei(wednesday, 13, 30)) == date(2026, 12, 3)  # the close itself
    assert session_of(taipei(wednesday, 23, 59)) == date(2026, 12, 3)


def test_friday_after_the_close_and_the_weekend_belong_to_monday() -> None:
    friday = date(2026, 12, 4)
    monday = date(2026, 12, 7)
    assert session_of(taipei(friday, 10, 0)) == friday
    assert session_of(taipei(friday, 15, 0)) == monday
    assert session_of(taipei(date(2026, 12, 5), 11, 0)) == monday  # Saturday
    assert session_of(taipei(date(2026, 12, 6), 23, 0)) == monday  # Sunday
    assert session_of(taipei(monday, 8, 0)) == monday


def test_a_utc_instant_is_read_in_taipei_time() -> None:
    # 05:40 UTC on Wednesday is 13:40 in Taipei: after the close
    assert session_of(datetime(2026, 12, 2, 5, 40, tzinfo=UTC)) == date(2026, 12, 3)
    assert session_of(datetime(2026, 12, 2, 5, 20, tzinfo=UTC)) == date(2026, 12, 2)


# --- which timestamp a media row uses -------------------------------------------------------


def test_the_publisher_time_is_used_when_it_is_believable() -> None:
    published = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    seen = published + timedelta(hours=9)
    assert media_moment(published, seen) == (published, "published", False)
    # a few minutes of clock skew is tolerated
    skew = media_moment(seen + timedelta(minutes=5), seen)
    assert skew[1] == "published"


def test_a_publisher_time_after_the_first_sighting_falls_back_to_the_first_sighting() -> None:
    seen = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    moment, basis, date_only = media_moment(seen + timedelta(hours=3), seen)
    assert (moment, basis, date_only) == (seen, "first_seen", False)


def test_a_midnight_publisher_time_is_flagged_as_a_bare_date() -> None:
    published = taipei(date(2026, 12, 2), 0, 0).astimezone(UTC)
    moment, basis, date_only = media_moment(published, published + timedelta(days=1))
    assert (moment, basis, date_only) == (published, "published", True)


# --- lead and label ----------------------------------------------------------------------------


def test_lead_is_positive_when_the_media_came_first() -> None:
    official = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    assert lead_hours(official, official - timedelta(hours=30)) == 30.0
    assert lead_hours(official, official + timedelta(hours=2)) == -2.0


@pytest.mark.parametrize(
    ("hours", "label"),
    [
        (30.0, "media_first"),
        (1.01, "media_first"),
        (1.0, "simultaneous"),
        (0.0, "simultaneous"),
        (-1.0, "simultaneous"),
        (-1.01, "official_first"),
        (-75.0, "official_first"),
    ],
)
def test_the_label_has_a_one_hour_band_either_side(hours: float, label: str) -> None:
    assert lead_label(hours) == label


def test_median_lead() -> None:
    assert median_lead([]) is None
    assert median_lead([30.0, -24.5, 2.0]) == 2.0
    assert median_lead([30.0, -24.0]) == 3.0


# --- topics and terms ---------------------------------------------------------------------------


def test_the_topic_is_the_classifier_category_or_a_title_rule() -> None:
    assert event_topic("公告本公司董事會決議買回庫藏股", "buyback") == "buyback"
    assert event_topic("公告本公司召開法人說明會相關訊息", "other") == "investor_conference"
    assert event_topic("本公司受邀參加凱基證券舉辦之線上法人說明會", "other") == "conference_guest"
    assert event_topic("公告本公司115年11月份自結合併營收", "other") == "monthly_revenue"
    assert event_topic("公告本公司董事會通過115年第三季財務報告", "other") == "earnings"
    assert event_topic("本公司取得廠務工程之相關資料", "other") is None


def test_title_terms_drop_boilerplate_and_the_company_name() -> None:
    terms = title_terms("公告本公司重要子公司鼎晉生技股份有限公司取得臨床試驗主要療效分析結果")
    assert "鼎晉生技" in terms and "臨床試驗" in terms
    assert not any("本公司" in t or "公告" in t for t in terms)
    named = title_terms("台積電公告取得廠房", names=("台積電",))
    assert not any("台積電" in t for t in named)
    assert "wiwynn" in title_terms("代子公司Wiwynn International Corporation公告")


# --- linking ------------------------------------------------------------------------------------

BASE = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
NAMES = company_names("2330.TW", "台積電")


def official(key: str, title: str, category: str, offset_hours: float = 0.0, linkable=True):
    return OfficialItem(key, BASE + timedelta(hours=offset_hours), title, category, linkable)


def report(key: str, headline: str, offset_hours: float):
    return MediaItem(key, BASE + timedelta(hours=offset_hours), headline)


def linked(officials, media, names=NAMES) -> dict[str, list[str]]:
    links, _ = link_media(officials, media, names)
    return {link.official_key: link.media_keys for link in links}


def test_a_report_links_by_topic_when_it_names_the_company() -> None:
    event = official("e", "公告本公司董事會決議買回庫藏股", "buyback")
    assert linked([event], [report("m", "台積電啟動庫藏股護盤", 5)]) == {"e": ["m"]}
    # a topic word without the company name is somebody else's story
    assert linked([event], [report("m", "大立光啟動庫藏股護盤", 5)]) == {"e": []}
    # the company name without a topic word is not about the announcement
    assert linked([event], [report("m", "台積電今天股價創高", -5)]) == {"e": []}


def test_a_report_links_by_a_shared_distinctive_term_without_a_topic() -> None:
    event = official("e", "代子公司鼎晉生技股份有限公司公告取得新藥臨床試驗結果", "other")
    assert linked([event], [report("m", "生技股暫停交易 鼎晉生技今起停牌", -9)]) == {"e": ["m"]}


def test_attending_somebody_elses_conference_is_not_the_companys_own_investor_day() -> None:
    guest = official("e", "本公司參加JPMorgan舉辦之投資人說明會", "other")
    own = official("own", "公告本公司將於11月30日召開第三季法人說明會", "other", -100)
    # the company's own 法說 coverage does not belong to the broker conference it attended
    assert linked([guest], [report("m", "台積電法說》毛利率創高", -2)]) == {"e": []}
    assert linked([guest], [report("m", "台積電參加摩根舉辦之法說會", 1)]) == {"e": ["m"]}
    # ... and goes to the company's own announcement when there is one
    got = linked([guest, own], [report("m", "台積電法說》毛利率創高", -2)])
    assert got == {"e": [], "own": ["m"]}


def test_the_window_is_three_days_before_and_five_days_after() -> None:
    event = official("e", "公告本公司董事會決議買回庫藏股", "buyback")
    headline = "台積電買回庫藏股"
    for hours, expected in [(-72, True), (-72.01, False), (120, True), (120.01, False)]:
        got = linked([event], [report("m", headline, hours)])["e"]
        assert (got == ["m"]) is expected, hours


def test_a_roundup_headline_is_never_linked() -> None:
    event = official("e", "公告本公司董事會決議買回庫藏股", "buyback")
    assert linked([event], [report("m", "台積電入列00878 ETF換股名單 買回庫藏股公司一覽", 1)]) == {
        "e": []
    }


def test_a_report_goes_to_the_announcement_with_the_most_evidence_then_the_nearest() -> None:
    buyback = official("buyback", "公告本公司董事會決議買回庫藏股", "buyback", 0)
    dividend = official("dividend", "公告本公司董事會決議配發現金股利", "dividend", 2)
    got = linked([buyback, dividend], [report("m", "台積電庫藏股買回", 1)])
    assert got == {"buyback": ["m"], "dividend": []}
    # same evidence for both: the one nearer in time takes it
    twin = official("twin", "公告本公司董事會決議買回庫藏股第二次", "buyback", 40)
    got = linked([buyback, twin], [report("m", "台積電買回庫藏股", 30)])
    assert got == {"buyback": [], "twin": ["m"]}


def test_a_schedule_row_is_never_linked_and_gets_no_group() -> None:
    schedule = official("s", "台積電 除息預告", "dividend", linkable=False)
    links, unlinked = link_media([schedule], [report("m", "台積電除息倒數", 1)], NAMES)
    assert links == [] and unlinked == ["m"]


def test_unlinked_reports_are_returned_in_time_order() -> None:
    links, unlinked = link_media(
        [], [report("b", "台積電新聞", 5), report("a", "台積電新聞二", 1)], NAMES
    )
    assert links == [] and unlinked == ["a", "b"]


# --- price windows ---------------------------------------------------------------------------


def days(count: int, start: date = date(2026, 12, 1)) -> list[date]:
    out, day = [], start
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def test_stock_returns_follow_change_over_previous_close() -> None:
    rows = [(date(2026, 12, 1), 110.0, 10.0), (date(2026, 12, 2), 99.0, -11.0)]
    got = stock_returns(rows)
    assert got[date(2026, 12, 1)] == pytest.approx(0.1)
    assert got[date(2026, 12, 2)] == pytest.approx(-0.1)
    # a row with no usable previous close has no return
    assert stock_returns([(date(2026, 12, 3), 5.0, 5.0)]) == {}


def test_a_window_compounds_and_is_measured_against_the_market() -> None:
    sessions = days(4)
    stock = {sessions[0]: 0.10, sessions[1]: 0.10}
    market = dict.fromkeys(sessions, 0.0) | {sessions[0]: 0.05}
    move = window_move(sessions[:2], stock, market, expected=2)
    assert move.stock_pct == 21.0
    assert move.market_pct == 5.0
    assert move.excess_pct == 16.0
    assert (move.sessions, move.expected) == (2, 2)
    empty = window_move([], stock, market, expected=3)
    assert empty.stock_pct is None and (empty.sessions, empty.expected) == (0, 3)


def test_three_sessions_before_five_after_and_the_after_part_may_be_short() -> None:
    sessions = days(12)  # Tue 2026-12-01 .. Wed 2026-12-16
    market = dict.fromkeys(sessions, 0.01)
    stock = dict.fromkeys(sessions, 0.02)
    anchor = sessions[6]
    price = group_price(anchor, stock, market)
    assert price.session == anchor
    assert price.session_return_pct == 2.0 and price.market_session_pct == 1.0
    assert (price.before.sessions, price.before.expected) == (3, 3)
    assert (price.after.sessions, price.after.expected) == (5, 5)
    # the anchor is 3 sessions from the end of the data: only 3 sessions after it exist
    late = group_price(sessions[8], stock, market)
    assert (late.after.sessions, late.after.expected) == (3, 5)
    # a session that has no price yet (the next session after the last row)
    future = group_price(date(2026, 12, 17), stock, market)
    assert future.session_return_pct is None
    assert future.after.sessions == 0 and future.after.stock_pct is None
    assert future.before.sessions == 3
    # the first session of the data has nothing before it
    first = group_price(sessions[0], stock, market)
    assert first.before.sessions == 0


def test_the_pre_announcement_move_stops_before_the_announcements_own_session() -> None:
    sessions = days(6)
    stock = {sessions[0]: 0.03, sessions[1]: 0.02, sessions[2]: 0.50}
    market = dict.fromkeys(sessions, 0.0)
    move = pre_move(sessions[0], sessions[2], stock, market)
    assert move is not None and move.sessions == 2
    assert move.stock_pct == pytest.approx(5.06)  # 1.03 * 1.02 - 1; the 50% day is excluded
    assert pre_move(sessions[2], sessions[2], stock, market) is None
    assert pre_move(sessions[3], sessions[2], stock, market) is None


# --- review fixes: direction, months, ranking, stop terms, date-only ---------------------------


def test_a_report_before_the_announcement_needs_a_shared_term_not_just_a_topic_word() -> None:
    event = official("e", "公告本公司董事會決議買回庫藏股", "buyback")
    # topic word + company name, but nothing in common with the title: only after it links
    assert linked([event], [report("m", "台積電啟動庫藏股護盤", -5)]) == {"e": []}
    assert linked([event], [report("m", "台積電啟動庫藏股護盤", 5)]) == {"e": ["m"]}
    # a shared distinctive term links in both directions
    assert linked([event], [report("m", "台積電買回庫藏股護盤", -5)]) == {"e": ["m"]}
    # within the one-hour band a topic hit is enough
    assert linked([event], [report("m", "台積電啟動庫藏股護盤", -0.5)]) == {"e": ["m"]}
    assert linked([event], [report("m", "台積電啟動庫藏股護盤", -1.5)]) == {"e": []}


def test_a_monthly_revenue_report_must_name_the_month_of_the_announcement() -> None:
    event = official("e", "公告本公司115年10月份自結合併營收", "other")
    assert linked([event], [report("m", "台積電9月營收創高", 2)]) == {"e": []}
    assert linked([event], [report("m", "台積電月營收創高", 2)]) == {"e": []}
    assert linked([event], [report("m", "台積電10月營收創高", 2)]) == {"e": ["m"]}
    # "10月" is not "0月" nor the tail of "110月"
    assert linked([event], [report("m", "台積電110月營收", 2)]) == {"e": []}


def test_a_topic_hit_does_not_beat_two_shared_terms() -> None:
    dividend = official("dividend", "公告本公司董事會決議配發現金股利", "dividend")
    trial = official("trial", "公告取得新藥臨床試驗結果", "other")
    got = linked([dividend, trial], [report("m", "台積電配息 新藥臨床試驗結果出爐", 2)])
    assert got == {"dividend": [], "trial": ["m"]}
    # one shared term and a topic hit on the other: the topic hit leads
    other = official("other", "公告取得臨床試驗結果", "other")
    got = linked([dividend, other], [report("m", "台積電配息 臨床試驗", 2)])
    assert got == {"dividend": ["m"], "other": []}


def test_generic_corporate_terms_are_not_distinctive() -> None:
    for title in (
        "公告本公司董事會決議召開股東常會",
        "公告本公司為子公司背書保證",
        "公告本公司資金貸與他公司",
        "公告子公司精密工業股份有限公司相關事宜",
    ):
        assert title_terms(title) == frozenset(), title


def test_the_companys_own_legal_name_is_not_a_distinctive_term() -> None:
    terms = title_terms("公告鴻海興邦實業股份有限公司取得土地使用權", names=("鴻海",))
    assert not any("興邦" in t or "邦實" in t or "海興" in t for t in terms)
    # another company's legal name still is
    other = title_terms("公告大立光電股份有限公司取得專利授權", names=("鴻海",))
    assert "大立光電" in other


def test_a_date_only_report_has_no_lead_on_the_announcement_date_and_counts_from_its_end() -> None:
    official_at = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)  # 16:00 Taipei, Dec 2
    same = Reported(datetime(2026, 12, 1, 16, 0, tzinfo=UTC), date_only=True)  # Dec 2 00:00
    assert group_lead(official_at, [same]) == ("same_day", None, True)
    earlier = Reported(datetime(2026, 11, 30, 16, 0, tzinfo=UTC), date_only=True)  # Dec 1 00:00
    label, lead, approximate = group_lead(official_at, [earlier])
    assert (label, lead, approximate) == ("media_first", 16.0, True)
    # a timed report clearly before the announcement outranks a same-day date-only one
    timed = Reported(official_at - timedelta(hours=5))
    assert group_lead(official_at, [same, timed]) == ("media_first", 5.0, False)
    # ... but a timed report after it leaves the order unknown
    after = Reported(official_at + timedelta(hours=5))
    assert group_lead(official_at, [same, after]) == ("same_day", None, True)
    assert group_lead(official_at, [after]) == ("official_first", -5.0, False)


def test_a_date_only_report_needs_a_shared_term_only_when_on_an_earlier_day() -> None:
    event = official("e", "公告本公司董事會決議買回庫藏股", "buyback")  # Dec 2 16:00 Taipei
    headline = "台積電啟動庫藏股護盤"
    same_day = MediaItem("m", datetime(2026, 12, 1, 16, 0, tzinfo=UTC), headline, True)
    earlier = MediaItem("m", datetime(2026, 11, 30, 16, 0, tzinfo=UTC), headline, True)
    assert link_media([event], [same_day], NAMES)[0][0].media_keys == ["m"]
    assert link_media([event], [earlier], NAMES)[0][0].media_keys == []


def test_an_implausibly_early_publisher_time_is_flagged() -> None:
    seen = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert is_early(seen - timedelta(hours=36, minutes=1), seen)
    assert not is_early(seen - timedelta(hours=36), seen)


def test_an_unscheduled_closure_is_marked_closed() -> None:
    sessions = days(6)
    market = {d: 0.0 for d in sessions if d != sessions[2]}
    stock = {d: 0.0 for d in market}
    assert group_price(sessions[2], stock, market).closed
    assert not group_price(sessions[1], stock, market).closed
    # nothing after it: simply not priced yet
    assert not group_price(sessions[5] + timedelta(days=1), stock, market).closed
