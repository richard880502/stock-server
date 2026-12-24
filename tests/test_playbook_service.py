"""The playbook service over the in-memory store: every status, data readiness, review days
and holdings. A small market of ten stocks; the rulebook is the packaged one with short lists."""

from __future__ import annotations

import ast
import json
from datetime import date, datetime, timedelta
from importlib import resources
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from quant_signal.application.playbook import PlaybookService, review_days
from quant_signal.application.screener import PRESET_BY_KEY, VERSION
from quant_signal.application.stocks import StockNotFound
from quant_signal.domain.etf import EtfDay
from quant_signal.domain.market_position import IndexClose
from quant_signal.domain.models import MarketFactorSnapshot, MarketStockDay
from quant_signal.domain.playbook import Holding, Odds, OddsSet, PlaybookStats
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.factor_study import sample_indexes

TAIPEI = ZoneInfo("Asia/Taipei")
FRIDAY = date(2026, 12, 18)
WEDNESDAY = date(2026, 12, 16)
ROOT = Path(__file__).resolve().parents[1]

# symbol -> surprise score; 1111 and 2222 make the list of two
STOCKS = {f"{n}{n}{n}{n}.TW": 90.0 - n * 5 for n in range(1, 10)} | {"5483.TWO": 10.0}
A, B, C, D = "1111.TW", "2222.TW", "3333.TW", "4444.TW"

ODDS = Odds(
    trades=200,
    entry_dates=40,
    unfilled=3,
    open_trades=2,
    win_rate_pct=47,
    avg_win_pct=14,
    avg_loss_pct=-7,
    payoff=2,
    breakeven_win_pct=33.3,
    expectancy_pct=2.1,
    median_pct=-0.8,
    worst_pct=-41,
    win_rate_low=43,
    win_rate_high=51,
    expectancy_low=0.6,
    expectancy_high=3.7,
    mae_p90_pct=-18,
    median_sessions=34,
    after_design_trades=0,
    first_day=date(2019, 5, 3),
    last_day=FRIDAY,
    designed_on=date(2026, 12, 23),
)


def book(name="quarter_line_lists_v1.json", **changes):
    text = resources.files("quant_signal").joinpath("rulebooks", name).read_text("utf-8")
    data = json.loads(text)
    data["setups"] = [{**setup, "top_n": 2, "keep_top": 3} for setup in data["setups"]][:1]
    data.update(changes)
    return rules.parse_rulebook(json.dumps(data), PRESET_BY_KEY)


def weekdays(start: date, end: date) -> list[date]:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [day for day in days if day.weekday() < 5]


def at(day: date, hour: int = 20) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=TAIPEI)


def stock_day(symbol, day, close=100.0, change=0.0, margin=-1):
    margin = margin_of(symbol) if margin == -1 else margin
    return MarketStockDay(
        symbol=symbol,
        name=f"股{symbol[:4]}",
        market=symbol.split(".")[1],
        trading_date=day,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        change=change,
        volume=1_000_000,
        turnover_value=1e8,
        foreign_net=1000,
        trust_net=0,
        dealer_net=0,
        total_net=1000,
        margin_balance=margin,
        available_at=at(day, 15),
        source="test",
    )


def _rank_of(symbol):
    return list(STOCKS).index(symbol)


def margin_of(symbol):
    return 2000 - _rank_of(symbol) * 100


def snapshot(symbol, day, score, *, flags=(), metrics=None, close=100.0):
    values = {
        "avg_turnover_20d": 1e8,
        "revenue_surprise": 2.0,
        "revenue_vs_12m_high_pct": 5.0,
        "revenue_yoy_pct": 30.0,
        "ret_5d": 1.0,
        "ret_60d": _rank_of(symbol) * -1.0 + 20,
        "ma60_gap_pct": 5.0,
        "market_cap": 1e10,
    }
    values.update(metrics or {})
    return MarketFactorSnapshot(
        symbol=symbol,
        trading_date=day,
        version=VERSION,
        name=f"股{symbol[:4]}",
        market=symbol.split(".")[1],
        close=close,
        change_pct=0.0,
        scores={"surprise": score},
        metrics=values,
        flags=list(flags),
        available_at=at(day, 16),
    )


class World:
    def __init__(self, *, market_up=True, last=FRIDAY, holidays=(), rulebook=None):
        self.repo = MemoryQuantRepository()
        self.sessions = [d for d in weekdays(date(2026, 8, 3), last) if d not in holidays]
        self.last = last
        self.market_up = market_up
        self.book = rulebook or book()
        self.service = PlaybookService(self.repo, rulebooks=[self.book])

    async def fill(self, *, stats="enough", index=True, last_margin=-1, rows=None):
        await self.repo.upsert_market_stock_days(
            [
                stock_day(symbol, day, margin=last_margin if day == self.last else -1)
                for day in self.sessions
                for symbol in STOCKS
            ]
        )
        if index:
            await self.set_index(self.market_up)
        for day in [*review_days(self.sessions), *self.sessions[-3:]]:
            await self.set_snapshot(day, rows)
        if stats:
            await self.set_stats(stats)
        return self

    async def set_index(self, up, until=None):
        step = 10 if up else -10
        await self.repo.save_index_closes(
            [
                IndexClose(
                    market="TW",
                    trading_date=day,
                    close=20000 + step * i,
                    source="test",
                    available_at=at(day, 14),
                )
                for i, day in enumerate(self.sessions)
                if until is None or day <= until
            ]
        )

    async def set_snapshot(self, day, rows=None):
        overrides = rows or {}
        await self.repo.replace_market_factors(
            day,
            VERSION,
            [
                snapshot(symbol, day, **{"score": score, **overrides.get(symbol, {})})
                for symbol, score in STOCKS.items()
            ],
        )

    async def set_stats(self, grade):
        await self.repo.save_playbook_stats(
            PlaybookStats(
                rulebook_id=self.book.id,
                version=self.book.version,
                spec_hash=rules.spec_hash(self.book),
                batch=uuid4(),
                setups={
                    s.key: OddsSet(setup=s.key, label=s.label, normal=ODDS, evidence_grade=grade)
                    for s in self.book.setups
                },
                computed_at=at(self.last),
                seconds=1,
            )
        )

    async def verdict(self, symbol, **kwargs):
        return await self.service.for_symbol(symbol, now=at(self.last), **kwargs)

    async def today(self):
        await self.service.build_day(at(self.last))
        return await self.service.today(at(self.last))


def condition(verdict, key):
    return next(item for item in verdict.entry.conditions if item.key == key)


# --------------------------------------------------------------------------- statuses


async def test_a_listed_stock_with_the_market_on_and_enough_evidence_can_enter():
    world = await World().fill()
    verdict = await world.verdict(A)
    assert (verdict.status, verdict.setup.rank, verdict.review_date) == ("enter", 1, FRIDAY)
    assert verdict.odds_state == "ready" and verdict.data_complete
    assert verdict.entry.sessions_left == 4
    assert {level.key for level in verdict.levels} >= {"close", "ma60", "typical_deep_dip"}
    assert next(f for f in verdict.facts if f.id == "stock.rank.surprise").text == "第 1 名"
    today = await world.today()
    assert [(e.symbol, e.status) for e in today.lists[0].entries] == [(A, "enter"), (B, "enter")]
    assert today.market.exposure == 1


async def test_no_stock_can_enter_while_the_market_rule_is_out():
    world = await World(market_up=False).fill()
    for symbol in STOCKS:
        assert (await world.verdict(symbol)).status != "enter"
    verdict = await world.verdict(A)
    assert verdict.status == "wait" and "大盤" in verdict.headline
    assert condition(verdict, "market").status == "fail"
    assert [c.key for c in verdict.contradictions] == ["listed_market_off"]
    today = await world.today()
    assert {e.status for e in today.lists[0].entries} == {"wait"}
    assert "空手" in today.market.state_text


@pytest.mark.parametrize(
    ("stats", "state", "headline"),
    [
        (None, "computing", "歷史勝率計算中"),
        ("weak", "ready", "歷史成績未達門檻，先等待"),
        ("poor", "ready", "歷史成績未達門檻，先等待"),
    ],
)
async def test_without_enough_evidence_it_only_waits_and_says_why(stats, state, headline):
    world = await World().fill(stats=stats)
    verdict = await world.verdict(A)
    assert (verdict.status, verdict.odds_state, verdict.headline) == ("wait", state, headline)
    assert verdict.status_reason


async def test_disposition_and_crowded_margin_are_avoided():
    world = await World().fill(rows={A: {"score": 85, "flags": ("disposition",)}})
    verdict = await world.verdict(A)
    assert verdict.status == "avoid" and verdict.avoid[0].key == "disposition"
    assert condition(verdict, "avoid_disposition").status == "fail"

    # B has by far the highest margin usage and the worst 60-day return.
    world = await World().fill(rows={B: {"score": 80, "metrics": {"ret_60d": -30.0}}})
    await world.repo.upsert_market_stock_days([stock_day(B, FRIDAY, margin=20000)])
    verdict = await world.verdict(B)
    assert verdict.status == "avoid" and verdict.avoid[0].key == "margin_crowded_weak"
    assert any(f.id == "risk.margin_usage_pct" and "%" in f.text for f in verdict.facts)


async def test_a_stock_no_setup_selected_is_not_listed_and_has_no_win_rate():
    world = await World().fill()
    verdict = await world.verdict(C)
    assert (verdict.status, verdict.odds, verdict.odds_state) == ("not_listed", None, "unavailable")
    assert "不代表會跌" in verdict.status_reason
    assert condition(verdict, "listed_surprise").status == "fail"
    assert "rank_drop" not in [c.key for c in verdict.exits.conditions]


async def test_missing_inputs_are_unknown_never_a_pass():
    world = await World().fill(rows={D: {"score": 70, "metrics": {"revenue_surprise": None}}})
    verdict = await world.verdict(D)
    assert verdict.status == "insufficient"
    assert condition(verdict, "listed_surprise").status == "unknown"
    assert "revenue.surprise" in [m.id for m in verdict.missing]
    # Without the index close of the day the market rule cannot be told.
    world = await World().fill(index=False)
    await world.set_index(True, until=world.sessions[-2])
    verdict = await world.service.for_symbol(A, as_of=FRIDAY)
    assert verdict.status == "wait"
    assert condition(verdict, "market").status == "unknown"


async def test_an_unknown_symbol_is_not_found():
    world = await World().fill()
    with pytest.raises(StockNotFound):
        await world.verdict("0000.TW")


async def test_an_etf_only_gets_the_market_condition_and_prices():
    world = await World().fill()
    await world.repo.upsert_etf_days(
        [
            EtfDay(
                symbol="0050.TW",
                name="台灣50",
                market="TW",
                trading_date=day,
                open=50,
                high=51,
                low=49,
                close=50,
                volume=1,
                turnover_value=50,
                trades=1,
                available_at=at(day, 15),
                source="test",
            )
            for day in world.sessions
        ]
    )
    verdict = await world.verdict("0050.TW")
    assert (verdict.status, verdict.odds_state, verdict.odds) == ("not_listed", "unavailable", None)
    assert [c.key for c in verdict.entry.conditions] == ["market"]
    assert verdict.exits.conditions == []
    # Marked as held it says the same: no exit applies, nothing is "triggered".
    world.market_up = False
    await world.set_index(False)
    held = await world.service.holding_status("0050.TW", date(2026, 12, 14), 40, now=at(FRIDAY))
    assert (held.status, held.triggered, held.conditions) == ("hold", [], [])
    assert held.pnl_pct == 25 and "ETF" in held.note
    assert "close" in [level.key for level in verdict.levels]


async def test_an_expired_list_waits():
    world = World()
    world.book = book(entry={"trigger": "weekly_review", "valid_sessions": 1})
    world.service = PlaybookService(world.repo, rulebooks=[world.book])
    world.last = date(2026, 12, 16)
    world.sessions = [d for d in world.sessions if d <= world.last]
    await world.fill()
    verdict = await world.verdict(A)
    assert verdict.review_date == date(2026, 12, 11)
    assert verdict.status == "wait" and "下一次" in verdict.headline
    assert condition(verdict, "window").status == "fail"


# --------------------------------------------------------------------------- data readiness


async def test_the_previous_day_is_kept_until_six_the_next_morning():
    thursday = date(2026, 12, 17)
    world = await World().fill(last_margin=None)

    days = await world.service.build_day(at(FRIDAY, 20))
    assert [(d.trading_date, d.data_complete) for d in days] == [(thursday, True)]
    today = await world.service.today(at(FRIDAY, 20))
    assert today.as_of == thursday and not today.data_complete
    assert "融資融券" in today.data_note and "12/17" in today.data_note
    verdict = await world.service.for_symbol(A, now=at(FRIDAY, 20))
    assert verdict.as_of == thursday and "融資融券" in verdict.data_note

    early = await world.service.build_day(at(date(2026, 12, 19), 5))
    assert early[0].trading_date == thursday
    late = await world.service.build_day(at(date(2026, 12, 19), 7))
    assert (late[0].trading_date, late[0].data_complete) == (FRIDAY, False)
    today = await world.service.today(at(date(2026, 12, 19), 7))
    assert "融資融券缺漏" in today.data_note

    # The data arrives: the day is computed again.
    await world.repo.upsert_market_stock_days([stock_day(s, FRIDAY) for s in STOCKS])
    done = await world.service.build_day(at(date(2026, 12, 19), 9))
    assert done[0].data_complete
    assert (await world.service.today(at(date(2026, 12, 19), 9))).data_note is None


async def test_today_reads_only_the_stored_day(monkeypatch):
    world = await World().fill(last_margin=None)
    await world.service.build_day(at(FRIDAY, 20))

    async def heavy(*args, **kwargs):
        raise AssertionError("/today must not compute anything")

    for name in ("list_market_factors", "list_index_closes", "list_market_stock_rows"):
        monkeypatch.setattr(world.repo, name, heavy)
    asked = []
    dates = world.repo.list_market_trading_dates

    async def newest(market, *, as_of, limit, require=None):
        asked.append(limit)
        return await dates(market, as_of=as_of, limit=limit, require=require)

    monkeypatch.setattr(world.repo, "list_market_trading_dates", newest)
    today = await world.service.today(at(FRIDAY, 21))
    assert "今天的融資融券還沒公布" in today.data_note and asked == [1]
    # Past midnight the same stored note does not call it today any more.
    today = await world.service.today(at(date(2026, 12, 19), 2))
    assert "12/18 的融資融券還沒公布" in today.data_note


async def test_stock_pages_share_one_reading_of_the_market(monkeypatch):
    world = await World().fill()
    calls = []
    read = world.repo.list_market_factors

    async def counted(day, version):
        calls.append(day)
        return await read(day, version)

    monkeypatch.setattr(world.repo, "list_market_factors", counted)
    assert (await world.verdict(A)).status == "enter"
    once = len(calls)
    assert (await world.verdict(B)).status == "enter" and len(calls) == once
    # New statistics, or new data, are seen at once.
    world.repo.playbook_stats.clear()
    await world.set_stats("weak")
    assert (await world.verdict(A)).status == "wait"


async def test_building_twice_changes_nothing_and_the_first_run_says_so():
    world = await World().fill()
    first = await world.service.today(at(FRIDAY))
    assert first.as_of is None and first.data_note == "第一次計算中"
    one = await world.service.build_day(at(FRIDAY, 18))
    two = await world.service.build_day(at(FRIDAY, 21))
    assert one == two
    assert len(world.repo.playbook_days) == 1


async def test_new_and_dropped_names_and_weeks_on_the_list():
    world = await World().fill()
    previous = date(2026, 12, 11)
    await world.set_snapshot(previous, {C: {"score": 99}})  # C displaced B a week ago
    today = await world.today()
    entries = {e.symbol: e for e in today.lists[0].entries}
    assert entries[B].is_new and entries[B].weeks_on_list == 1
    assert not entries[A].is_new and entries[A].weeks_on_list > 1
    assert [(d.setup, d.symbol) for d in today.dropped] == [("surprise", C)]
    assert entries[B].listed_text == "本週新上榜" and "週" in entries[A].listed_text
    assert "每週" in today.refresh_text


# The snapshot of a review day from before the list's indicators existed.
UNRANKED = {s: {"score": None, "metrics": {"revenue_surprise": None}} for s in STOCKS}


async def test_a_review_day_older_than_the_indicators_says_so():
    monday = date(2026, 12, 21)
    world = await World(last=monday).fill()
    await world.set_snapshot(FRIDAY, UNRANKED)
    today = await world.today()
    assert (today.review_date, today.lists[0].entries) == (FRIDAY, [])
    assert today.lists[0].note == (
        "12/18 的選股資料沒有這份名單需要的指標（指標是之後才加入的），"
        "下一次名單更新後才會有名單。"
    )
    # The last list has not been replaced, so nothing dropped out of it.
    assert today.dropped == []
    for symbol in (A, C):
        verdict = await world.verdict(symbol)
        assert (verdict.status, verdict.headline) == ("insufficient", "資料不足")
        assert verdict.status_reason == (
            "12/18 的選股資料沒有名單需要的指標（指標是之後才加入的），"
            "下一次名單更新後才能判斷。"
        )
        assert condition(verdict, "listed_surprise").status == "unknown"
        assert verdict.odds is None


async def test_a_list_nobody_qualifies_for_has_no_such_note():
    world = await World().fill()
    assert (await world.today()).lists[0].note is None
    world = await World().fill(rows={s: {"metrics": {"avg_turnover_20d": 1.0}} for s in STOCKS})
    today = await world.today()
    assert (today.lists[0].entries, today.lists[0].note) == ([], None)
    assert (await world.verdict(A)).status == "not_listed"


async def test_a_day_stored_before_the_note_existed_still_loads():
    world = await World().fill()
    row = (await world.service.build_day(at(FRIDAY)))[0]
    del row.payload["lists"][0]["note"]
    await world.repo.save_playbook_day(row)
    assert (await world.service.today(at(FRIDAY))).lists[0].note is None


async def test_a_review_day_without_the_indicators_judges_no_holding():
    monday = date(2026, 12, 21)
    world = await World(last=monday).fill()
    await world.set_snapshot(FRIDAY, UNRANKED)
    # Bought from an earlier list: nobody lost a rank on a day nobody could be ranked.
    held = await world.service.holding_status(A, date(2026, 12, 14), now=at(monday))
    assert held.rule_bought and held.triggered == []
    # Bought after that day: whether it followed the rules cannot be told.
    bought = await world.service.holding_status(A, monday, now=at(monday))
    assert not bought.rule_bought and "無法判斷" in bought.note


# --------------------------------------------------------------------------- review days


def test_a_week_with_friday_off_is_reviewed_like_the_study_samples():
    friday_off = date(2026, 12, 11)
    days = [d for d in weekdays(date(2026, 11, 2), date(2026, 12, 18)) if d != friday_off]
    assert review_days(days) == [days[i] for i in sample_indexes(days, min_history=0)]
    thursday = date(2026, 12, 10)
    until_thursday = [d for d in days if d <= thursday]
    assert thursday not in review_days(until_thursday)  # not yet known to be the last
    monday = date(2026, 12, 14)
    assert review_days([*until_thursday, monday])[-1] == thursday


async def test_review_day_of_the_service():
    world = await World(holidays=(date(2026, 12, 11),), last=date(2026, 12, 14)).fill()
    assert await world.service.review_day(date(2026, 12, 14)) == date(2026, 12, 10)


# --------------------------------------------------------------------------- holdings


async def test_a_stock_not_bought_by_the_rules_has_no_rank_exit():
    world = await World().fill()
    holding = await world.service.holding_status(C, date(2026, 12, 1), 90, now=at(FRIDAY))
    assert not holding.rule_bought and "勝率不適用" in holding.note
    assert holding.status == "hold" and holding.pnl_pct == pytest.approx(11.11)
    assert [c.key for c in holding.conditions] == ["market_off"]

    old = await world.service.holding_status(A, date(2026, 8, 3), now=at(FRIDAY))
    assert not old.rule_bought and "無法判斷" in old.note


async def test_dropping_out_of_the_list_triggers_on_the_review_day():
    world = await World().fill()
    for day in (date(2026, 12, 11), FRIDAY):
        await world.set_snapshot(day, {A: {"score": 1}})
    holding = await world.service.holding_status(A, date(2026, 12, 7), now=at(FRIDAY))
    assert holding.rule_bought and holding.status == "exit"
    assert [(t.key, t.trigger_date) for t in holding.triggered] == [
        ("rank_drop", date(2026, 12, 11))
    ]


async def set_levels(world, levels):
    """Index closes from the end backwards; the earlier sessions rise slowly to 20000."""
    first = len(world.sessions) - len(levels)
    closes = [20000 - (first - i) for i in range(first)] + levels
    await world.repo.save_index_closes(
        [
            IndexClose(
                market="TW",
                trading_date=day,
                close=close,
                source="test",
                available_at=at(day, 14),
            )
            for day, close in zip(world.sessions, closes, strict=True)
        ]
    )


async def test_a_market_exit_that_is_over_no_longer_says_sell():
    world = await World().fill(index=False)
    off = world.sessions[-8]  # the third close below the line
    await set_levels(world, [15000.0] * 5 + [25000.0] * 5)
    holding = await world.service.holding_status(A, date(2026, 11, 30), now=at(FRIDAY))
    assert holding.status != "exit" and holding.triggered == []
    assert f"大盤轉弱（{off.month}/{off.day}）" in holding.note and "已解除" in holding.note
    market = next(c for c in holding.conditions if c.key == "market_off")
    assert market.status == "fail" and "收盤起成立" not in market.needed_text

    # Weak again: the date is that of the current spell.
    world = await World().fill(index=False)
    await set_levels(world, [15000.0] * 5 + [25000.0] * 5 + [15000.0] * 4)
    holding = await world.service.holding_status(A, date(2026, 11, 30), now=at(FRIDAY))
    assert holding.status == "exit"
    assert [t.trigger_date for t in holding.triggered] == [world.sessions[-2]]


async def test_a_partial_target_is_a_warning_and_the_rest_is_kept():
    rulebook = book("revenue_hold_v1.json", status="active")
    world = await World(rulebook=rulebook).fill()
    rises = [d for d in world.sessions if d > date(2026, 12, 14)]
    await world.repo.upsert_market_stock_days(
        [stock_day(A, d, close=109.0 + 9 * i, change=9.0) for i, d in enumerate(rises)]
    )
    holding = await world.service.holding_status(A, date(2026, 12, 14), now=at(FRIDAY))
    assert holding.return_pct > 20
    assert holding.status == "watch" and "先賣出一部分" in holding.headline
    assert [t.key for t in holding.triggered] == ["take_profit"]


async def test_a_purchase_before_the_stored_prices_has_no_return():
    rulebook = book("revenue_hold_v1.json", status="active")
    world = await World(rulebook=rulebook).fill()
    holding = await world.service.holding_status(A, date(2020, 1, 2), 50, now=at(FRIDAY))
    assert holding.return_pct is None and holding.pnl_pct == pytest.approx(100)
    assert next(c for c in holding.conditions if c.key == "take_profit").status == "unknown"
    assert "買進日早於" in holding.note


@pytest.mark.parametrize(
    ("levels", "exposure", "said"),
    [
        # Out; one close back above the line: days are missing, not a price move.
        ([15000.0] * 5 + [25000.0], 0, "已在均線上方連續 1 日，再 2 日就轉為可進場"),
        ([15000.0] * 5, 0, "才到今天的均線"),
        ([15000.0] * 2, 1, "已在均線下方連續 2 日，再 1 日就轉為空手"),
    ],
)
async def test_the_market_text_says_what_is_really_missing(levels, exposure, said):
    world = await World().fill(index=False)
    await set_levels(world, levels)
    verdict = await world.verdict(A)
    needed = condition(verdict, "market").needed_text
    assert said in needed
    market = (await world.today()).market
    assert market.exposure == exposure
    if "連續" in said:
        assert "還差" not in needed and "%" not in market.change_text
        assert said.split("，")[1] in market.change_text


@pytest.mark.parametrize(
    ("ex_date", "limits", "warned"),
    [
        ("2026-12-18", True, False),  # today: tomorrow is an ordinary day again
        ("2026-12-21", False, True),  # the next session
        ("2026-12-22", True, True),
    ],
)
async def test_limits_are_hidden_only_right_before_the_ex_date(ex_date, limits, warned):
    away = (date.fromisoformat(ex_date) - FRIDAY).days
    metrics = {"next_ex_date": ex_date, "days_to_ex": away}
    world = await World().fill(rows={A: {"score": 85, "metrics": metrics}})
    verdict = await world.verdict(A)
    assert ("limit_up" in {level.key for level in verdict.levels}) == limits
    assert ("ex_date_near" in {c.key for c in verdict.contradictions}) == warned


async def test_the_validity_skips_scheduled_holidays():
    wednesday = date(2026, 12, 23)
    world = await World(last=wednesday).fill()
    verdict = await world.verdict(A)
    # Session 4 of the list of the 18th; Friday the 25th is a holiday.
    assert verdict.entry.sessions_left == 1
    assert verdict.entry.valid_until == date(2026, 12, 24)
    world = await World(last=date(2026, 12, 22)).fill()
    verdict = await world.verdict(A)
    assert (verdict.entry.sessions_left, verdict.entry.valid_until) == (2, date(2026, 12, 24))
    world = await World(last=date(2026, 12, 21)).fill()
    assert (await world.verdict(A)).entry.valid_until == date(2026, 12, 24)


async def test_a_suspended_stock_is_called_that_and_its_price_is_dated():
    world = await World().fill()
    last = date(2026, 12, 9)
    for key, row in list(world.repo.market_stock_days.items()):
        if row.symbol == A and row.trading_date > last:
            del world.repo.market_stock_days[key]
    kept = [snapshot(s, FRIDAY, score) for s, score in STOCKS.items() if s != A]
    await world.repo.replace_market_factors(FRIDAY, VERSION, kept)
    verdict = await world.verdict(A)
    assert verdict.status == "insufficient" and "停牌" in verdict.status_reason
    assert "12/9" in verdict.status_reason
    assert next(f for f in verdict.facts if f.id == "price.close").as_of == last
    assert "12/9" in next(level for level in verdict.levels if level.key == "close").note


async def test_near_the_rank_limit_it_says_watch():
    world = await World().fill(rows={})
    await world.set_snapshot(FRIDAY, {B: {"score": 71}})  # third of three
    holding = await world.service.holding_status(B, date(2026, 12, 14), now=at(FRIDAY))
    assert holding.status == "watch" and holding.headline.startswith("名次第")


async def test_a_rank_beyond_the_limit_between_reviews_is_a_warning_not_a_trigger():
    wednesday = date(2026, 12, 23)
    world = await World(last=wednesday).fill()
    await world.set_snapshot(wednesday, {A: {"score": 1}})
    holding = await world.service.holding_status(A, date(2026, 12, 21), now=at(wednesday))
    assert holding.rule_bought and holding.status == "watch" and not holding.triggered
    rank = next(c for c in holding.conditions if c.key == "rank_drop")
    assert rank.status == "fail" and "檢查日" in rank.needed_text
    verdict = await world.verdict(A)
    assert next(c for c in verdict.exits.conditions if c.key == "rank_drop").status == "fail"


async def test_the_market_turning_sells_only_where_the_rules_say_so():
    world = await World(market_up=False).fill()
    holding = await world.service.holding_status(A, date(2026, 12, 14), now=at(FRIDAY))
    assert holding.status == "exit" and holding.triggered[0].key == "market_off"

    shadow = book("revenue_hold_v1.json", status="active")
    world = await World(market_up=False, rulebook=shadow).fill()
    holding = await world.service.holding_status(A, date(2026, 12, 14), now=at(FRIDAY))
    assert holding.status == "hold" and not holding.triggered
    assert [c.key for c in holding.conditions] == ["time_stop", "take_profit"]


async def test_holdings_of_a_user_appear_on_the_card():
    world = await World().fill()
    user = uuid4()
    await world.repo.save_playbook_holding(
        Holding(user_id=user, symbol=A, entry_date=date(2026, 12, 14), updated_at=at(FRIDAY))
    )
    assert (await world.verdict(A, user_id=user)).holding.status == "hold"
    assert (await world.verdict(A, user_id=uuid4())).holding is None
    items = (await world.service.holdings(user)).items
    assert [(i.symbol, i.name) for i in items] == [(A, "股1111")]


async def test_holdings_read_the_market_once_however_many_there_are(monkeypatch):
    world = await World().fill()
    user = uuid4()
    calls = []
    read = world.repo.list_market_factors

    async def counted(day, version):
        calls.append(day)
        return await read(day, version)

    monkeypatch.setattr(world.repo, "list_market_factors", counted)
    for symbol in (A, B, C):
        await world.repo.save_playbook_holding(
            Holding(
                user_id=user, symbol=symbol, entry_date=date(2026, 12, 14), updated_at=at(FRIDAY)
            )
        )
    assert len((await world.service.holdings(user)).items) == 3
    assert len(calls) == len(set(calls))


# --------------------------------------------------------------------------- rules, no model


async def test_rules_lists_every_rulebook_with_its_text_and_odds():
    shadow = book("revenue_hold_v1.json")
    world = await World().fill()
    service = PlaybookService(world.repo, rulebooks=[world.book, shadow])
    response = await service.rules()
    assert response.active_id == "quarter_line_lists"
    active, trial = response.rulebooks
    assert active.plain_text and active.odds_by_setup["surprise"].normal == ODDS
    assert trial.status == "shadow" and trial.odds_by_setup == {}
    days = await service.build_day(at(FRIDAY))
    assert [d.rulebook_id for d in days] == ["quarter_line_lists", "revenue_hold"]


def test_nothing_here_can_call_a_model():
    for name in ("application/playbook.py", "application/playbook_evidence.py",
                 "quant/price_levels.py"):
        tree = ast.parse((ROOT / "src" / "quant_signal" / name).read_text("utf-8"))
        modules = {
            node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        }
        assert not [m for m in modules if "llm" in m or "adapters" in m or "httpx" in m]
