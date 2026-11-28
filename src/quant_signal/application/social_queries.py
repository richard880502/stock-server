"""Crowd-layer metrics (群眾面) built at read time from posts and their observations.

Everything is *as of* a Taipei date: only posts first fetched by the end of that day count, and
each post carries the newest figures observed by then, so a push count fetched tomorrow never
changes yesterday's view. These are attention and tone, not trading signals.

Definitions (also the contract the frontend builds against):

- ``posts``: original posts naming the stock in their title (a ``Re:`` reply is not counted: a
  long thread would otherwise count once per answer), per Taipei post date.
- ``pushes`` / ``boos`` / ``comments``: totals of 推 / 噓 / (推+噓+→) over those posts, from the
  comment totals actually read (a post not read yet adds nothing; today's totals are partial).
- ``attention.z``: today's ``posts`` against the mean and sample standard deviation of the
  stock's own daily ``posts`` over the 20 trading days before ``as_of`` that the reader covered
  (a day counts as covered when a run succeeded at or after 18:00 that day, so days before
  collection began are not zeros). Fewer than 5 covered days: level ``unknown``. The deviation
  is floored at 1 post (a flat history must not make one extra post look infinite) and z is
  capped at +-10. ``high`` z >= 2, ``low`` z <= -1, else ``normal``.
- ``sudden``: z >= 3 and ``posts`` >= 5.
- ``mood.push_ratio``: pushes / (pushes + boos) of today's posts; ``label`` null (and no judgement)
  under 5 comments of either kind.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from quant_signal.application.derivatives_data import recent_sessions
from quant_signal.application.official_queries import as_of_cutoff
from quant_signal.application.ports import QuantRepository
from quant_signal.application.social_matching import load_market_names
from quant_signal.domain.social import (
    CrowdAttention,
    CrowdDay,
    CrowdMood,
    CrowdRow,
    CrowdToday,
    CrowdTotals,
    CrowdWindow,
    MarketCrowd,
    SocialPostView,
    SocialStatus,
    StockCrowd,
)

TAIPEI = ZoneInfo("Asia/Taipei")
BASELINE_SESSIONS = 20
MIN_BASELINE_DAYS = 5
MIN_MOOD_SAMPLE = 5
SUDDEN_Z = 3.0
SUDDEN_POSTS = 5
HIGH_Z, LOW_Z, Z_CAP = 2.0, -1.0, 10.0
WINDOW_DAYS = 7
COVERED_FROM = time(18, 0)
MAX_HISTORY_DAYS = 120


@dataclass
class DayTotals:
    posts: int = 0
    pushes: int = 0
    boos: int = 0
    comments: int = 0
    categories: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def add_post(day: DayTotals, view: SocialPostView) -> None:
    day.posts += 1
    day.categories[view.category] += 1
    if view.pushes is not None:
        day.pushes += view.pushes
        day.boos += view.boos or 0
        day.comments += view.pushes + (view.boos or 0) + (view.arrows or 0)


def per_day(views: list[SocialPostView], symbol: str | None) -> dict[date, DayTotals]:
    days: dict[date, DayTotals] = defaultdict(DayTotals)
    for view in views:
        if view.is_reply or (symbol is not None and symbol not in view.symbols):
            continue
        add_post(days[view.post_date], view)
    return days


def attention(today_posts: int, baseline: list[int]) -> tuple[CrowdAttention, float | None]:
    """The attention figures for ``today_posts`` against covered baseline days (see module)."""
    if len(baseline) < MIN_BASELINE_DAYS:
        return CrowdAttention(baseline_days=len(baseline)), None
    mean = statistics.fmean(baseline)
    std = statistics.stdev(baseline)
    z = max(-Z_CAP, min(Z_CAP, (today_posts - mean) / max(std, 1.0)))
    level = "high" if z >= HIGH_Z else "low" if z <= LOW_Z else "normal"
    return (
        CrowdAttention(
            z=round(z, 2),
            baseline_mean=round(mean, 2),
            baseline_days=len(baseline),
            level=level,
            sudden=z >= SUDDEN_Z and today_posts >= SUDDEN_POSTS,
        ),
        z,
    )


def mood(pushes: int, boos: int) -> CrowdMood:
    sample = pushes + boos
    if sample < MIN_MOOD_SAMPLE:
        return CrowdMood(sample=sample)
    ratio = pushes / sample
    label = "推多於噓" if ratio >= 0.6 else "噓多於推" if ratio <= 0.4 else "相當"
    return CrowdMood(push_ratio=round(ratio, 3), label=label, sample=sample)


class CrowdService:
    def __init__(
        self,
        repository: QuantRepository,
        *,
        enabled: bool = True,
        now: datetime | None = None,
    ) -> None:
        self.repository = repository
        self.enabled = enabled
        self._now = now

    def _clock(self) -> datetime:
        return self._now or datetime.now(UTC)

    async def _covered(self, start: date, end: date) -> set[date]:
        """Days with a successful run at or after 18:00 Taipei (so the day's posts were read)."""
        since = datetime.combine(start, time(0), TAIPEI)
        until = datetime.combine(end, time.max, TAIPEI)
        covered: set[date] = set()
        for run in await self.repository.social_runs(since, until):
            local = run.finished_at.astimezone(TAIPEI)
            if run.ok and local.time() >= COVERED_FROM:
                covered.add(local.date())
        return covered

    async def _baseline_days(self, as_of: date) -> list[date]:
        return recent_sessions(as_of - timedelta(days=1), BASELINE_SESSIONS)

    async def _status(self) -> SocialStatus:
        last = await self.repository.social_last_run()
        return SocialStatus(
            last_fetched_at=last.finished_at if last else None,
            ok=last.ok if last else None,
            blocked_until=await self.repository.social_blocked_until(),
        )

    def _notice(
        self, status: SocialStatus, data_through: datetime | None, level: str | None = None
    ) -> str | None:
        if not self.enabled:
            return "群眾面資料來源已關閉。"
        if status.blocked_until is not None and status.blocked_until > self._clock():
            return "股板來源暫時無法讀取，資料可能落後。"
        if data_through is None:
            return "尚無股板資料。"
        if level == "unknown":
            return "股板資料累積不足 5 個交易日，關注度暫不分級。"
        return None

    async def stock(self, symbol: str, *, as_of: date, days: int = 30) -> StockCrowd:
        symbol = symbol.strip().upper()
        days = max(1, min(days, MAX_HISTORY_DAYS))
        result = StockCrowd(symbol=symbol, as_of=as_of, window=CrowdWindow(days=WINDOW_DAYS))
        if not self.enabled:
            result.notice = self._notice(SocialStatus(), None)
            return result
        cutoff = as_of_cutoff(as_of)
        baseline_days = await self._baseline_days(as_of)
        start = min(as_of - timedelta(days=days - 1), baseline_days[0] if baseline_days else as_of)
        views = await self.repository.social_post_views(start, as_of, cutoff, symbol)
        totals = per_day(views, symbol)
        covered = await self._covered(start, as_of)
        last = await self.repository.social_last_run(cutoff, ok_only=True)
        result.data_through = last.finished_at if last else None

        today = totals.get(as_of, DayTotals())
        result.today = CrowdToday(
            posts=today.posts, pushes=today.pushes, boos=today.boos, comments=today.comments
        )
        window = [
            totals[as_of - timedelta(days=offset)]
            for offset in range(WINDOW_DAYS)
            if (as_of - timedelta(days=offset)) in totals
        ]
        result.window = CrowdWindow(
            days=WINDOW_DAYS,
            posts=sum(d.posts for d in window),
            pushes=sum(d.pushes for d in window),
            boos=sum(d.boos for d in window),
        )
        baseline = [totals.get(day, DayTotals()).posts for day in baseline_days if day in covered]
        result.attention, _ = attention(today.posts, baseline)
        result.mood = mood(today.pushes, today.boos)
        result.categories = dict(sorted(today.categories.items(), key=lambda kv: (-kv[1], kv[0])))
        for offset in range(days - 1, -1, -1):
            day = as_of - timedelta(days=offset)
            known = day in covered or day == as_of
            item = totals.get(day, DayTotals())
            result.history.append(
                CrowdDay(
                    date=day,
                    posts=item.posts if known else None,
                    pushes=item.pushes if known else None,
                    boos=item.boos if known else None,
                )
            )
        status = await self._status()
        result.notice = self._notice(status, result.data_through, result.attention.level)
        return result

    async def market(self, *, as_of: date, limit: int = 10) -> MarketCrowd:
        result = MarketCrowd(as_of=as_of)
        status = await self._status()
        result.status = status
        if not self.enabled:
            result.notice = self._notice(status, None)
            return result
        cutoff = as_of_cutoff(as_of)
        baseline_days = await self._baseline_days(as_of)
        start = min(
            baseline_days[0] if baseline_days else as_of, as_of - timedelta(days=WINDOW_DAYS)
        )
        views = [
            view
            for view in await self.repository.social_post_views(start, as_of, cutoff)
            if not view.is_reply
        ]
        covered = await self._covered(start, as_of)
        last = await self.repository.social_last_run(cutoff, ok_only=True)
        result.data_through = last.finished_at if last else None
        todays = [view for view in views if view.post_date == as_of]
        result.totals = CrowdTotals(
            posts=len(todays),
            matched=sum(1 for view in todays if view.symbols),
            unmatched=sum(1 for view in todays if not view.symbols),
        )
        symbols = sorted({symbol for view in todays for symbol in view.symbols})
        names = await load_market_names(self.repository) if symbols else {}
        window_start = as_of - timedelta(days=WINDOW_DAYS - 1)
        rows: list[CrowdRow] = []
        for symbol in symbols:
            totals = per_day(views, symbol)
            today = totals.get(as_of, DayTotals())
            baseline = [
                totals.get(day, DayTotals()).posts for day in baseline_days if day in covered
            ]
            figures, _ = attention(today.posts, baseline)
            rows.append(
                CrowdRow(
                    symbol=symbol,
                    name=names.get(symbol),
                    posts=today.posts,
                    window_posts=sum(
                        item.posts for day, item in totals.items() if window_start <= day <= as_of
                    ),
                    z=figures.z,
                    push_ratio=mood(today.pushes, today.boos).push_ratio,
                    sample=today.pushes + today.boos,
                    level=figures.level,
                    sudden=figures.sudden,
                )
            )
        rows.sort(key=lambda row: (-row.posts, -row.window_posts, row.symbol))
        result.most_discussed = rows[: max(limit, 0)]
        result.sudden = sorted(
            (row for row in rows if row.sudden), key=lambda row: (-(row.z or 0), row.symbol)
        )[: max(limit, 0)]
        result.notice = self._notice(status, result.data_through)
        return result
