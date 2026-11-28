"""In-memory twin of ``db/social_repository.py`` (tests and demo mode)."""

from __future__ import annotations

from datetime import date, datetime

from quant_signal.domain.social import (
    PushCandidate,
    SocialLatest,
    SocialObservation,
    SocialPost,
    SocialPostView,
    SocialRun,
)
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.social_models import SocialPostRow, SocialRunRow
from quant_signal.infrastructure.db.social_repository import social_reduce_observations


class MemorySocialMixin:
    def _social(self) -> dict:
        if not hasattr(self, "_social_state"):
            self._social_state = {
                "posts": {},  # post_id -> SocialPost
                "observations": [],  # SocialObservation
                "runs": [],  # SocialRun
                "blocked_until": None,
            }
        return self._social_state

    async def social_known_post_ids(self, post_ids: list[str]) -> set[str]:
        return set(post_ids) & set(self._social()["posts"])

    async def add_social_posts(self, posts: list[SocialPost]) -> int:
        store, inserted = self._social()["posts"], 0
        for post in posts:
            if post.post_id not in store:
                enforce_column_limits(SocialPostRow, post.model_dump())
                store[post.post_id] = post.model_copy(deep=True)
                inserted += 1
        return inserted

    async def touch_social_posts(self, post_ids: list[str], at: datetime) -> None:
        for post_id in post_ids:
            if post_id in self._social()["posts"]:
                self._social()["posts"][post_id].last_checked_at = at

    async def social_latest(self, post_ids: list[str]) -> dict[str, SocialLatest]:
        wanted = set(post_ids)
        rows = [row for row in self._social()["observations"] if row.post_id in wanted]
        return social_reduce_observations(rows)

    async def add_social_observations(self, rows: list[SocialObservation]) -> int:
        store = self._social()["observations"]
        keys = {(row.post_id, row.available_at) for row in store}
        written = 0
        for row in rows:
            if (row.post_id, row.available_at) not in keys:
                keys.add((row.post_id, row.available_at))
                store.append(row.model_copy())
                written += 1
        return written

    async def social_push_candidates(self, since: datetime) -> list[PushCandidate]:
        found = [
            post
            for post in self._social()["posts"].values()
            if post.posted_at >= since and post.fetch_key and post.symbols and not post.is_reply
        ]
        latest = await self.social_latest([post.post_id for post in found])
        return [
            PushCandidate(
                post_id=post.post_id,
                fetch_key=post.fetch_key,
                posted_at=post.posted_at,
                counts_at=latest[post.post_id].counts_at if post.post_id in latest else None,
            )
            for post in sorted(found, key=lambda p: p.posted_at, reverse=True)
        ]

    async def social_post_views(
        self, start: date, end: date, cutoff: datetime, symbol: str | None = None
    ) -> list[SocialPostView]:
        found = [
            post
            for post in self._social()["posts"].values()
            if start <= post.post_date <= end
            and post.first_seen_at <= cutoff
            and (symbol is None or symbol in post.symbols)
        ]
        observed = [
            row
            for row in self._social()["observations"]
            if row.available_at <= cutoff and row.post_id in {p.post_id for p in found}
        ]
        latest = social_reduce_observations(observed)
        views = []
        for post in found:
            figures = latest.get(post.post_id) or SocialLatest()
            views.append(
                SocialPostView(
                    post_id=post.post_id,
                    post_date=post.post_date,
                    category=post.category,
                    is_reply=post.is_reply,
                    symbols=sorted(post.symbols),
                    posted_at=post.posted_at,
                    net_pushes=figures.net_pushes,
                    pushes=figures.pushes,
                    boos=figures.boos,
                    arrows=figures.arrows,
                )
            )
        return views

    async def record_social_run(self, run: SocialRun) -> None:
        enforce_column_limits(SocialRunRow, run.model_dump())
        runs = self._social()["runs"]
        if not any((r.slot, r.started_at) == (run.slot, run.started_at) for r in runs):
            runs.append(run.model_copy())

    async def social_runs(self, since: datetime, until: datetime | None = None) -> list[SocialRun]:
        return sorted(
            (
                run
                for run in self._social()["runs"]
                if run.finished_at >= since and (until is None or run.finished_at <= until)
            ),
            key=lambda run: run.finished_at,
        )

    async def social_last_run(self, until: datetime | None = None, *, ok_only: bool = False):
        runs = [
            run
            for run in self._social()["runs"]
            if (until is None or run.finished_at <= until) and (run.ok or not ok_only)
        ]
        return max(runs, key=lambda run: run.finished_at, default=None)

    async def social_first_ok_run(self, before: datetime | None = None) -> datetime | None:
        return min(
            (
                run.finished_at
                for run in self._social()["runs"]
                if run.ok and (before is None or run.finished_at <= before)
            ),
            default=None,
        )

    async def social_blocked_until(self) -> datetime | None:
        return self._social()["blocked_until"]

    async def set_social_blocked_until(self, until: datetime | None, at: datetime) -> None:
        self._social()["blocked_until"] = until

    async def purge_social_text(self, titles_before: datetime, keys_before: datetime) -> int:
        cleared = 0
        for post in self._social()["posts"].values():
            if post.posted_at < keys_before:
                post.fetch_key = None
            if post.posted_at < titles_before and post.title is not None:
                post.title = None
                cleared += 1
        return cleared
