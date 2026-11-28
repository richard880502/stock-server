"""Postgres storage for the crowd layer (群眾面). Helpers are prefixed ``_social_``."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from quant_signal.domain.social import (
    SOURCE,
    PushCandidate,
    SocialLatest,
    SocialObservation,
    SocialPost,
    SocialPostView,
    SocialRun,
)
from quant_signal.infrastructure.db.social_models import (
    SocialObservationRow,
    SocialPostRow,
    SocialPostSymbolRow,
    SocialRunRow,
    SocialStateRow,
)

_SOCIAL_CHUNK = 400


def _social_chunks(items: list, size: int = _SOCIAL_CHUNK):
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def social_reduce_observations(rows: list[SocialObservation]) -> dict[str, SocialLatest]:
    """Newest figures per post from observations (any order): the index score comes from the
    newest observation that has one, the comment counts from the newest that has them."""
    latest: dict[str, SocialLatest] = {}
    for row in sorted(rows, key=lambda r: r.available_at):
        current = latest.setdefault(row.post_id, SocialLatest())
        if row.net_pushes is not None:
            current.net_pushes = row.net_pushes
        if row.pushes is not None:
            current.pushes, current.boos, current.arrows = row.pushes, row.boos, row.arrows
            current.counts_at = row.available_at
    return latest


class SocialRepositoryMixin:
    session: AsyncSession

    async def social_known_post_ids(self, post_ids: list[str]) -> set[str]:
        found: set[str] = set()
        for chunk in _social_chunks(post_ids):
            statement = select(SocialPostRow.post_id).where(SocialPostRow.post_id.in_(chunk))
            found.update((await self.session.execute(statement)).scalars())
        return found

    async def add_social_posts(self, posts: list[SocialPost]) -> int:
        """Insert posts not seen before (a known post is never rewritten); returns how many."""
        inserted = 0
        for chunk in _social_chunks(posts, 100):
            values = [post.model_dump(mode="python", exclude={"symbols"}) for post in chunk]
            statement = (
                insert(SocialPostRow)
                .values(values)
                .on_conflict_do_nothing()
                .returning(SocialPostRow.post_id)
            )
            new_ids = set((await self.session.execute(statement)).scalars())
            symbol_rows = [
                {"post_id": post.post_id, "symbol": symbol}
                for post in chunk
                if post.post_id in new_ids
                for symbol in post.symbols
            ]
            if symbol_rows:
                await self.session.execute(
                    insert(SocialPostSymbolRow).values(symbol_rows).on_conflict_do_nothing()
                )
            inserted += len(new_ids)
        await self.session.commit()
        return inserted

    async def touch_social_posts(self, post_ids: list[str], at: datetime) -> None:
        for chunk in _social_chunks(post_ids):
            await self.session.execute(
                update(SocialPostRow)
                .where(SocialPostRow.post_id.in_(chunk))
                .values(last_checked_at=at)
            )
        await self.session.commit()

    async def _social_observations(self, post_ids: list[str]) -> list[SocialObservation]:
        rows: list[SocialObservation] = []
        for chunk in _social_chunks(post_ids):
            statement = select(SocialObservationRow).where(SocialObservationRow.post_id.in_(chunk))
            for row in (await self.session.execute(statement)).scalars():
                rows.append(
                    SocialObservation(
                        post_id=row.post_id,
                        available_at=row.available_at,
                        net_pushes=row.net_pushes,
                        pushes=row.pushes,
                        boos=row.boos,
                        arrows=row.arrows,
                    )
                )
        return rows

    async def social_latest(self, post_ids: list[str]) -> dict[str, SocialLatest]:
        return social_reduce_observations(await self._social_observations(post_ids))

    async def add_social_observations(self, rows: list[SocialObservation]) -> int:
        written = 0
        for chunk in _social_chunks(rows):
            values = [row.model_dump(mode="python") for row in chunk]
            statement = insert(SocialObservationRow).values(values).on_conflict_do_nothing()
            written += (await self.session.execute(statement)).rowcount or 0
        await self.session.commit()
        return written

    async def social_push_candidates(self, since: datetime) -> list[PushCandidate]:
        """Original posts (not replies) newer than ``since`` that name a listed stock and can
        still be read."""
        statement = (
            select(SocialPostRow.post_id, SocialPostRow.fetch_key, SocialPostRow.posted_at)
            .where(
                SocialPostRow.posted_at >= since,
                SocialPostRow.fetch_key.is_not(None),
                SocialPostRow.is_reply.is_(False),
                SocialPostRow.post_id.in_(select(SocialPostSymbolRow.post_id)),
            )
            .order_by(SocialPostRow.posted_at.desc())
        )
        found = (await self.session.execute(statement)).all()
        latest = await self.social_latest([row.post_id for row in found])
        return [
            PushCandidate(
                post_id=row.post_id,
                fetch_key=row.fetch_key,
                posted_at=row.posted_at,
                counts_at=latest[row.post_id].counts_at if row.post_id in latest else None,
            )
            for row in found
        ]

    async def social_post_views(
        self, start: date, end: date, cutoff: datetime, symbol: str | None = None
    ) -> list[SocialPostView]:
        """Posts dated ``start..end`` first seen by ``cutoff``, with the figures as known then."""
        statement = select(
            SocialPostRow.post_id,
            SocialPostRow.post_date,
            SocialPostRow.category,
            SocialPostRow.is_reply,
            SocialPostRow.posted_at,
        ).where(
            SocialPostRow.post_date >= start,
            SocialPostRow.post_date <= end,
            SocialPostRow.first_seen_at <= cutoff,
        )
        if symbol is not None:
            statement = statement.where(
                SocialPostRow.post_id.in_(
                    select(SocialPostSymbolRow.post_id).where(SocialPostSymbolRow.symbol == symbol)
                )
            )
        found = (await self.session.execute(statement)).all()
        ids = [row.post_id for row in found]
        symbols: dict[str, list[str]] = {}
        for chunk in _social_chunks(ids):
            sym_statement = select(SocialPostSymbolRow.post_id, SocialPostSymbolRow.symbol).where(
                SocialPostSymbolRow.post_id.in_(chunk)
            )
            for post_id, sym in (await self.session.execute(sym_statement)).all():
                symbols.setdefault(post_id, []).append(sym)
        observed = [
            row for row in await self._social_observations(ids) if row.available_at <= cutoff
        ]
        latest = social_reduce_observations(observed)
        views = []
        for row in found:
            figures = latest.get(row.post_id) or SocialLatest()
            views.append(
                SocialPostView(
                    post_id=row.post_id,
                    post_date=row.post_date,
                    category=row.category,
                    is_reply=row.is_reply,
                    symbols=sorted(symbols.get(row.post_id, [])),
                    posted_at=row.posted_at,
                    net_pushes=figures.net_pushes,
                    pushes=figures.pushes,
                    boos=figures.boos,
                    arrows=figures.arrows,
                )
            )
        return views

    async def record_social_run(self, run: SocialRun) -> None:
        values = run.model_dump(mode="python")
        await self.session.execute(
            insert(SocialRunRow).values(source=SOURCE, **values).on_conflict_do_nothing()
        )
        await self.session.commit()

    async def social_runs(self, since: datetime, until: datetime | None = None) -> list[SocialRun]:
        statement = (
            select(SocialRunRow)
            .where(SocialRunRow.source == SOURCE, SocialRunRow.finished_at >= since)
            .order_by(SocialRunRow.finished_at)
        )
        if until is not None:
            statement = statement.where(SocialRunRow.finished_at <= until)
        return [
            SocialRun(
                slot=row.slot,
                started_at=row.started_at,
                finished_at=row.finished_at,
                ok=row.ok,
                pages=row.pages,
                new_posts=row.new_posts,
                matched=row.matched,
                requests=row.requests,
                blocked=row.blocked,
                note=row.note,
            )
            for row in (await self.session.execute(statement)).scalars()
        ]

    async def social_last_run(self, until: datetime | None = None, *, ok_only: bool = False):
        statement = select(SocialRunRow).where(SocialRunRow.source == SOURCE)
        if until is not None:
            statement = statement.where(SocialRunRow.finished_at <= until)
        if ok_only:
            statement = statement.where(SocialRunRow.ok.is_(True))
        row = (
            await self.session.execute(statement.order_by(SocialRunRow.finished_at.desc()).limit(1))
        ).scalar_one_or_none()
        if row is None:
            return None
        return SocialRun(
            slot=row.slot,
            started_at=row.started_at,
            finished_at=row.finished_at,
            ok=row.ok,
            pages=row.pages,
            new_posts=row.new_posts,
            matched=row.matched,
            requests=row.requests,
            blocked=row.blocked,
            note=row.note,
        )

    async def social_first_ok_run(self, before: datetime | None = None) -> datetime | None:
        """When the first successful run finished (known before ``before``)."""
        statement = select(func.min(SocialRunRow.finished_at)).where(
            SocialRunRow.source == SOURCE, SocialRunRow.ok.is_(True)
        )
        if before is not None:
            statement = statement.where(SocialRunRow.finished_at <= before)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def social_blocked_until(self) -> datetime | None:
        statement = select(SocialStateRow.blocked_until).where(SocialStateRow.source == SOURCE)
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def set_social_blocked_until(self, until: datetime | None, at: datetime) -> None:
        statement = insert(SocialStateRow).values(source=SOURCE, blocked_until=until, updated_at=at)
        statement = statement.on_conflict_do_update(
            index_elements=[SocialStateRow.source],
            set_={"blocked_until": until, "updated_at": at},
        )
        await self.session.execute(statement)
        await self.session.commit()

    async def purge_social_text(self, titles_before: datetime, keys_before: datetime) -> int:
        """Clear titles of posts older than ``titles_before`` and the post file name of posts
        older than ``keys_before``; the rows and their counts stay. Returns titles cleared."""
        await self.session.execute(
            update(SocialPostRow)
            .where(SocialPostRow.posted_at < keys_before, SocialPostRow.fetch_key.is_not(None))
            .values(fetch_key=None)
        )
        result = await self.session.execute(
            update(SocialPostRow)
            .where(SocialPostRow.posted_at < titles_before, SocialPostRow.title.is_not(None))
            .values(title=None)
        )
        await self.session.commit()
        return result.rowcount or 0
