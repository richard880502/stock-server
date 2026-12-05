"""Shared builders for the regulator-notice tests (canned FSC feeds, a memory repository)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from media_support import NAMES, Transport, make_settings, seeded_repo

from quant_signal.application.regulator_feeds import FEEDS, RegulatorIngestService
from quant_signal.domain.regulator import Kind, RegulatorNotice
from quant_signal.infrastructure.memory import MemoryQuantRepository

FIXTURES = Path(__file__).parent / "fixtures" / "regulator"
# Real responses of the four official feeds, trimmed to a few items each (2026-12-05).
FIXTURE_FILES: dict[str, str] = {
    "press": "fsc_press.xml",
    "announcement": "fsc_announcement.xml",
    "penalty": "fsc_penalty.xml",
    "interpretation": "fsc_interpretation.xml",
}
FEED_URLS: dict[str, str] = dict(FEEDS)
# A Monday 08:31 Taipei, just inside the regulator's poll window (08:30-19:00).
NOW = datetime(2026, 12, 7, 0, 31, tzinfo=UTC)


def fixture(kind: str) -> str:
    return (FIXTURES / FIXTURE_FILES[kind]).read_text(encoding="utf-8")


class FscTransport(Transport):
    """The FSC host as it really behaves: no ``ETag`` / ``Last-Modified`` and no 304, every
    poll is a full answer (checked live on 2026-12-05)."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.status:
            return httpx.Response(self.status[url])
        if url not in self.bodies:
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=self.bodies[url].encode(),
            headers={"content-type": "text/xml; charset=utf-8"},
        )


def fsc_transport(bodies: dict[str, str] | None = None) -> FscTransport:
    return FscTransport(
        bodies if bodies is not None else {FEED_URLS[kind]: fixture(kind) for kind in FIXTURE_FILES}
    )


def make_regulator_service(
    repo: MemoryQuantRepository, transport: Transport, **settings: object
) -> RegulatorIngestService:
    @asynccontextmanager
    async def scope() -> AsyncIterator[MemoryQuantRepository]:
        yield repo

    async def no_sleep(_: float) -> None:
        return None

    return RegulatorIngestService(
        scope, transport.provider(), make_settings(**settings), sleep=no_sleep
    )


def notice(
    kind: Kind = "penalty",
    serial: str = "1",
    title: str = "某公司違反證券管理法令處分案",
    day: date = date(2026, 12, 4),
    seen: datetime = NOW,
    symbols: list[str] | None = None,
) -> RegulatorNotice:
    table = {"press": "News", "announcement": "Bulletin", "penalty": "Penalty"}.get(kind, "NewsLaw")
    return RegulatorNotice(
        kind=kind,
        external_id=f"{table}:{serial}",
        title=title,
        url=f"https://www.fsc.gov.tw/ch/home.jsp?dataserno={serial}&dtable={table}",
        published_on=day,
        first_seen_at=seen,
        symbols=symbols or [],
    )


__all__ = [
    "NAMES",
    "NOW",
    "fixture",
    "fsc_transport",
    "make_regulator_service",
    "notice",
    "seeded_repo",
]
