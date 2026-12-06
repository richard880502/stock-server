"""Shared builders for the strategy-lab tests: a synthetic market, a fake model."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4

from quant_signal.application.factor_study import FactorStudyService
from quant_signal.application.screener import ScreenerSnapshotService
from quant_signal.domain.models import MarketStockDay, User
from quant_signal.infrastructure.memory import MemoryQuantRepository

SESSIONS = 170
NOW = datetime(2027, 4, 1, 3, 0, tzinfo=UTC)
ME, YOU = uuid4(), uuid4()


def weekdays(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


DAYS = weekdays(date(2027, 3, 26), SESSIONS)


def series(symbol: str, days: list[date], returns: list[float]) -> list[MarketStockDay]:
    rows: list[MarketStockDay] = []
    previous = 100.0
    for day, value in zip(days, returns, strict=True):
        close = previous * (1 + value)
        rows.append(
            MarketStockDay(
                symbol=symbol,
                name=f"股{symbol[:4]}",
                market="TWO" if symbol.endswith(".TWO") else "TW",
                trading_date=day,
                open=close,
                high=close * 1.001,
                low=close * 0.999,
                close=close,
                volume=1_000_000,
                turnover_value=5e8,
                change=close - previous,
                available_at=datetime.combine(day, time(10), tzinfo=UTC),
                source="twse_official",
            )
        )
        previous = close
    return rows


async def ranked_market() -> MemoryQuantRepository:
    """60 stocks with a constant daily return that rises with the stock number."""
    repo = MemoryQuantRepository()
    rows: list[MarketStockDay] = []
    for n in range(60):
        suffix = ".TWO" if n % 3 == 0 else ".TW"
        rows += series(f"{1000 + n}{suffix}", DAYS, [0.0004 * (n - 30)] * SESSIONS)
    await repo.upsert_market_stock_days(rows)
    return repo


def study_service(repo: MemoryQuantRepository) -> FactorStudyService:
    return FactorStudyService(
        repo, ScreenerSnapshotService(repo), clock=lambda: datetime(2027, 1, 1, tzinfo=UTC)
    )


async def studied_market():
    """A market whose factor study has run, so its panel is stored."""
    repo = await ranked_market()
    report = await study_service(repo).run()
    assert report is not None
    return repo, report


def user(user_id: UUID) -> User:
    return User(id=user_id, google_sub=f"g-{user_id}", email=f"{user_id}@x.com", created_at=NOW)


# A strategy that is valid against the real catalogue.
GOOD_SPEC = {
    "name": "高綜合分",
    "filters": [{"key": "avg_turnover_20d", "min": 20_000_000}],
    "sort": "composite",
    "order": "desc",
    "top_n": 20,
    "hold_sessions": 20,
    "rationale": "挑綜合分數高的流動股。",
}


class FakeLLM:
    """Canned answers popped in order (the last one repeats); an Exception is raised."""

    model_name = "fake-strategist"

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict]] = []

    async def complete_json(self, system_prompt: str, payload: dict) -> dict:
        self.calls.append((system_prompt, payload))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    async def stream_text(self, system_prompt, payload):  # pragma: no cover - unused
        yield ""
