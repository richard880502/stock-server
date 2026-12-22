from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from quant_signal.application import market_history
from quant_signal.application.market_history import (
    backfill_market_history,
    reset_market_history_state,
)
from quant_signal.domain.models import InstitutionalFlow, MarketStockDay
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.settings import Settings

# Saturday 2026-07-18, 12:00 Taipei. With a 30-day regular window the newest history day is
# 2026-06-17 (Wednesday).
NOW = datetime(2026, 7, 18, 4, 0, tzinfo=UTC)
START = date(2026, 6, 8)  # Monday: 8 weekdays to fill
LOOKBACK = 30
NEWEST_FIRST = [date(2026, 6, day) for day in (17, 16, 15, 12, 11, 10, 9, 8)]
RETRY = timedelta(minutes=10)


@pytest.fixture(autouse=True)
def _fresh_state():
    reset_market_history_state()
    yield
    reset_market_history_state()


class Exchange:
    def __init__(self, suffix: str) -> None:
        self.suffix = suffix
        self.calls: list[date] = []
        self.fail = False
        self.empty: set[date] = set()
        self.foreign_net: int | None = 0
        self.margin_balance: int | None = 5

    async def fetch_market_stock_day(self, trading_date: date) -> list[MarketStockDay]:
        self.calls.append(trading_date)
        if self.fail:
            raise RuntimeError("blocked")
        if trading_date in self.empty:
            return []
        return [
            MarketStockDay(
                symbol=f"1101.{self.suffix}",
                name="stock",
                market=self.suffix,
                trading_date=trading_date,
                open=10,
                high=11,
                low=9,
                close=10,
                volume=1000,
                turnover_value=10_000,
                available_at=datetime.combine(trading_date, time(10), tzinfo=UTC),
                source="fake",
                foreign_net=self.foreign_net,
                margin_balance=self.margin_balance,
            )
        ]


class EtfExchange(Exchange):
    """Supplies ETF rows like the real providers, so the ETF repair could run."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.etf_calls: list[date] = []

    async def fetch_market_day_rows(self, trading_date: date, *, flow_sink=None):
        rows = await self.fetch_market_stock_day(trading_date)
        if rows and flow_sink is not None:
            await flow_sink(
                [
                    InstitutionalFlow(
                        symbol=rows[0].symbol,
                        trading_date=trading_date,
                        foreign_buy=1,
                        foreign_sell=1,
                        foreign_net=0,
                        investment_trust_buy=0,
                        investment_trust_sell=0,
                        investment_trust_net=0,
                        dealer_buy=0,
                        dealer_sell=0,
                        dealer_net=0,
                        total_net=0,
                        available_at=rows[0].available_at,
                        source="fake",
                    )
                ]
            )
        return rows, []

    async def fetch_market_etf_day(self, trading_date: date) -> list:
        self.etf_calls.append(trading_date)
        return []


async def _run(repository, twse, tpex, *, now=NOW, attempts=None, per_tick=2) -> int:
    return await backfill_market_history(
        repository,
        twse,
        tpex,
        now=now,
        attempts={} if attempts is None else attempts,
        history_start=START,
        lookback_days=LOOKBACK,
        days_per_tick=per_tick,
        retry_after=RETRY,
    )


def _setup() -> tuple[MemoryQuantRepository, Exchange, Exchange]:
    return MemoryQuantRepository(), Exchange("TW"), Exchange("TWO")


def _recorded(repository: MemoryQuantRepository) -> set[tuple[str, str]]:
    return {(entry.symbol, entry.period) for entry in repository.fetch_coverage.values()}


async def test_nothing_is_fetched_during_the_trading_session() -> None:
    repository, twse, tpex = _setup()
    monday_10am = datetime(2026, 7, 20, 2, 0, tzinfo=UTC)

    assert await _run(repository, twse, tpex, now=monday_10am) == 0
    assert twse.calls == [] and tpex.calls == []


async def test_newest_pending_days_first_and_resumes_where_it_stopped() -> None:
    repository, twse, tpex = _setup()

    assert await _run(repository, twse, tpex) == 2
    assert twse.calls == tpex.calls == NEWEST_FIRST[:2]

    assert await _run(repository, twse, tpex, now=NOW + timedelta(minutes=1)) == 2
    assert twse.calls == tpex.calls == NEWEST_FIRST[:4]

    # A restarted worker finds the same place from fetch_coverage.
    reset_market_history_state()
    await _run(repository, twse, tpex, now=NOW + timedelta(minutes=2))
    assert twse.calls == tpex.calls == NEWEST_FIRST[:6]


async def test_the_regular_window_is_left_alone_and_a_finished_range_asks_nothing() -> None:
    repository, twse, tpex = _setup()

    for minute in range(4):
        await _run(repository, twse, tpex, now=NOW + timedelta(minutes=minute))
    assert twse.calls == tpex.calls == NEWEST_FIRST  # nothing newer than today - 31 days

    for later in (timedelta(minutes=5), timedelta(minutes=45)):  # cached, then re-read
        assert await _run(repository, twse, tpex, now=NOW + later) == 0
    assert twse.calls == tpex.calls == NEWEST_FIRST


async def test_only_the_exchange_that_lacks_a_day_is_asked() -> None:
    repository, twse, tpex = _setup()
    tpex.fail = True
    with pytest.raises(RuntimeError):
        await _run(repository, twse, tpex, per_tick=1)
    tpex.fail = False

    await _run(repository, twse, tpex, now=NOW + RETRY, per_tick=1)

    assert twse.calls == NEWEST_FIRST[:1]  # stored the first time, not asked again
    assert tpex.calls == [NEWEST_FIRST[0]] * 2


async def test_an_exchange_error_records_nothing_and_throttles_the_retry() -> None:
    repository, twse, tpex = _setup()
    attempts: dict[str, datetime] = {}
    twse.fail = True

    with pytest.raises(RuntimeError):
        await _run(repository, twse, tpex, attempts=attempts)
    assert _recorded(repository) == set() and tpex.calls == []

    twse.fail = False
    soon = NOW + timedelta(minutes=9)
    assert await _run(repository, twse, tpex, now=soon, attempts=attempts) == 0
    assert twse.calls == NEWEST_FIRST[:1]

    assert await _run(repository, twse, tpex, now=NOW + RETRY, attempts=attempts) == 2
    assert twse.calls[1:] == NEWEST_FIRST[:2]


async def test_no_etf_repair_requests_for_neighbouring_days() -> None:
    repository, twse, tpex = MemoryQuantRepository(), EtfExchange("TW"), EtfExchange("TWO")
    await _run(repository, twse, tpex)
    # Forget the ETF coverage, so an ETF repair would have something to ask for.
    for key, entry in list(repository.fetch_coverage.items()):
        if entry.dataset == "etf_day":
            del repository.fetch_coverage[key]

    await _run(repository, twse, tpex, now=NOW + timedelta(minutes=1))

    assert twse.etf_calls == [] and tpex.etf_calls == []


async def test_a_holiday_is_recorded_only_when_both_exchanges_are_empty(monkeypatch) -> None:
    repository, twse, tpex = MemoryQuantRepository(), EtfExchange("TW"), EtfExchange("TWO")
    holiday = NEWEST_FIRST[0]
    twse.empty = tpex.empty = {holiday}
    monkeypatch.setattr(market_history, "is_trading_day", lambda day: day != holiday)

    assert await _run(repository, twse, tpex) == 2

    entries = [e for e in repository.fetch_coverage.values() if e.period == holiday.isoformat()]
    assert sorted((e.symbol, e.dataset, e.status) for e in entries) == [
        ("TW", "etf_day", "empty"),
        ("TW", "market_stock_day", "empty"),
        ("TWO", "etf_day", "empty"),
        ("TWO", "market_stock_day", "empty"),
    ]


@pytest.mark.parametrize("empty_side", ["TW", "TWO"])
async def test_a_one_sided_empty_is_not_recorded_and_is_retried(empty_side: str) -> None:
    repository, twse, tpex = _setup()
    broken, other = (twse, tpex) if empty_side == "TW" else (tpex, twse)
    day = NEWEST_FIRST[0]
    broken.empty = {day}
    attempts: dict[str, datetime] = {}

    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
    assert _recorded(repository) == {(other.suffix, day.isoformat())}
    # The next tick waits, like after an error.
    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
    assert broken.calls == [day]

    broken.empty = set()
    assert await _run(repository, twse, tpex, now=NOW + RETRY, attempts=attempts, per_tick=1) == 1
    assert broken.calls == [day, day] and other.calls == [day]


@pytest.mark.parametrize("missing", ["foreign_net", "margin_balance"])
async def test_an_incomplete_day_is_neither_stored_nor_recorded(missing: str) -> None:
    repository, twse, tpex = MemoryQuantRepository(), EtfExchange("TW"), EtfExchange("TWO")
    setattr(twse, missing, None)
    setattr(tpex, missing, None)

    assert await _run(repository, twse, tpex) == 0

    assert twse.calls == tpex.calls == NEWEST_FIRST[:2]  # the next day is still tried
    assert repository.fetch_coverage == {}
    assert repository.market_stock_days == {} and repository.institutional_flows == {}


async def test_a_day_is_skipped_after_three_failures_and_older_days_proceed(caplog) -> None:
    repository, twse, tpex = _setup()
    broken = NEWEST_FIRST[0]
    tpex.empty = {broken}

    for attempt in range(3):
        await _run(repository, twse, tpex, now=NOW + attempt * RETRY, per_tick=1)
    assert f"leaving {broken}" in caplog.text

    assert await _run(repository, twse, tpex, now=NOW + 3 * RETRY, per_tick=1) == 1
    assert tpex.calls == [broken] * 3 + [NEWEST_FIRST[1]]
    assert ("TWO", broken.isoformat()) not in _recorded(repository)


async def test_a_day_that_keeps_raising_is_skipped_too() -> None:
    repository, twse, tpex = _setup()
    twse.fail = True
    for attempt in range(3):
        with pytest.raises(RuntimeError):
            await _run(repository, twse, tpex, now=NOW + attempt * RETRY, per_tick=1)
    twse.fail = False

    await _run(repository, twse, tpex, now=NOW + 3 * RETRY, per_tick=1)

    assert twse.calls == [NEWEST_FIRST[0]] * 3 + [NEWEST_FIRST[1]]


async def test_a_skipped_day_is_tried_again_a_day_later() -> None:
    """An outage delays days, it leaves no hole: the skip ends by itself."""
    repository, twse, tpex = _setup()
    broken = NEWEST_FIRST[0]
    tpex.empty = {broken}
    for attempt in range(3):
        await _run(repository, twse, tpex, now=NOW + attempt * RETRY, per_tick=1)
    tpex.empty = set()

    assert await _run(repository, twse, tpex, now=NOW + 3 * RETRY, per_tick=1) == 1
    assert ("TWO", broken.isoformat()) not in _recorded(repository)
    # A day later the range has gained one newer day; the skipped one comes right after it.
    later = NOW + 2 * RETRY + market_history.SKIP_FOR
    assert await _run(repository, twse, tpex, now=later, per_tick=2) == 2
    assert ("TWO", broken.isoformat()) in _recorded(repository)


async def test_no_rows_on_a_scheduled_trading_day_is_believed_only_the_second_time() -> None:
    """Both exchanges answering without rows on a day the calendar has as a trading day is
    either an unscheduled closure (a typhoon) or refused requests. It is recorded as a
    holiday only when it is still so after the day was left alone for a day."""
    repository, twse, tpex = _setup()
    closed = NEWEST_FIRST[0]
    assert market_history.is_trading_day(closed)
    twse.empty = tpex.empty = {closed}

    attempts: dict[str, datetime] = {}
    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
    assert not any(e.period == closed.isoformat() for e in repository.fetch_coverage.values())
    # The exchanges did answer: the day is set aside at once and the older days go on
    # with the very next tick, without the wait a failure causes.
    assert attempts == {}
    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 1
    assert twse.calls == [closed, NEWEST_FIRST[1]]

    later = NOW + market_history.SKIP_FOR
    assert await _run(repository, twse, tpex, now=later, per_tick=2) == 2
    entries = [e for e in repository.fetch_coverage.values() if e.period == closed.isoformat()]
    assert {(e.symbol, e.dataset, e.status) for e in entries} == {
        ("TW", "market_stock_day", "empty"),
        ("TWO", "market_stock_day", "empty"),
    }


async def test_many_empty_days_in_a_row_make_the_feed_wait() -> None:
    """A typhoon closes a day or two. More scheduled days in a row without rows look like
    refused requests, so from then on each one waits like a failure."""
    repository, twse, tpex = _setup()
    twse.empty = tpex.empty = set(NEWEST_FIRST[:4])
    attempts: dict[str, datetime] = {}

    for _ in range(2):
        assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
        assert attempts == {}
    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
    assert attempts == {market_history.MARKET_HISTORY: NOW}
    assert await _run(repository, twse, tpex, attempts=attempts, per_tick=1) == 0
    assert twse.calls == NEWEST_FIRST[:3]  # the fourth is not asked until the wait is over
    assert repository.fetch_coverage == {}

    # A stored day ends the run of closures.
    assert await _run(repository, twse, tpex, now=NOW + RETRY, attempts=attempts, per_tick=2) == 1
    assert market_history._closure_run == []


def test_history_start_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    def read() -> date | None:
        return Settings(_env_file=None).market_history_start  # type: ignore[call-arg]

    monkeypatch.delenv("MARKET_HISTORY_START", raising=False)
    assert read() == date(2019, 1, 1)
    monkeypatch.setenv("MARKET_HISTORY_START", "2022-03-01")
    assert read() == date(2022, 3, 1)
    monkeypatch.setenv("MARKET_HISTORY_START", "off")
    assert read() is None
    # Blank means "not set" for every variable of this app (env_ignore_empty).
    monkeypatch.setenv("MARKET_HISTORY_START", "")
    assert read() == date(2019, 1, 1)
