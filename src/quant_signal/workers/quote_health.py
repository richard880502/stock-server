"""Internal health probes and thread monitoring for the ingest service."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from quant_signal.application.quote_cache import HEALTH, LOCK

log = logging.getLogger(__name__)
THREAD_LIMIT = 128
THREAD_SAMPLE_SECONDS = 5
THREAD_LOG_SECONDS = 60


@dataclass
class QuoteHealth:
    owner: str | None = None
    collector: asyncio.subprocess.Process | None = None
    alive: float = field(default_factory=time.monotonic)
    threads: int = 0
    thread_limit_exceeded: bool = False


def native_thread_names(pid: int) -> Counter[str]:
    """Linux exposes SDK threads here even when Python has no Thread object for them."""
    names: Counter[str] = Counter()
    try:
        for task in Path(f"/proc/{pid}/task").iterdir():
            try:
                names[(task / "comm").read_text().strip()] += 1
            except (ProcessLookupError, FileNotFoundError):
                continue
    except OSError:
        # Threads can exit during enumeration, and /proc is unavailable on macOS.
        pass
    return names


async def monitor_threads(health: QuoteHealth) -> None:
    next_log = 0.0
    while True:
        now = time.monotonic()
        python = Counter(thread.name for thread in threading.enumerate())
        ingest = native_thread_names(os.getpid())
        collector = (
            native_thread_names(health.collector.pid) if health.collector else Counter()
        )
        health.threads = max(sum(ingest.values()), threading.active_count()) + sum(
            collector.values()
        )
        health.alive = now
        if health.threads >= THREAD_LIMIT:
            health.thread_limit_exceeded = True
            log.critical(
                "Ingest thread limit reached (%d/%d); restarting. "
                "Python=%s ingest_native=%s collector_native=%s",
                health.threads, THREAD_LIMIT, dict(python), dict(ingest), dict(collector),
            )
            # Let probes fail briefly. Exit even if SDK threads or an executor cannot join.
            await asyncio.sleep(THREAD_SAMPLE_SECONDS)
            process = health.collector
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                    await asyncio.wait_for(process.wait(), timeout=1)
                except (ProcessLookupError, TimeoutError):
                    pass
            os._exit(1)
        if now >= next_log:
            log.info(
                "Ingest threads=%d Python=%s ingest_native=%s collector_native=%s",
                health.threads, dict(python), dict(ingest), dict(collector),
            )
            next_log = now + THREAD_LOG_SECONDS
        await asyncio.sleep(THREAD_SAMPLE_SECONDS)


def create_health_app(health: QuoteHealth, redis: Any) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def is_live() -> bool:
        return not health.thread_limit_exceeded and time.monotonic() - health.alive < 30

    @app.get("/livez")
    async def live() -> JSONResponse:
        live_now = is_live()
        return JSONResponse(
            {"live": live_now, "threads": health.threads},
            status_code=200 if live_now else 503,
        )

    @app.get("/readyz")
    @app.get("/health")
    async def ready() -> JSONResponse:
        ready_now = False
        owner = health.owner
        if is_live() and owner is not None:
            try:
                lease, state = await asyncio.wait_for(redis.mget(LOCK, HEALTH), timeout=1.0)
                ready_now = lease == owner and state == "live" and health.owner == owner
            except Exception:
                pass
        return JSONResponse({"ready": ready_now}, status_code=200 if ready_now else 503)

    return app


class HealthServer(uvicorn.Server):
    def capture_signals(self):
        # The worker owns SIGTERM so it can stop and reap the collector before exiting.
        return nullcontext()


async def serve(health: QuoteHealth, redis: Any, host: str = "0.0.0.0", port: int = 8003) -> None:
    server = HealthServer(
        uvicorn.Config(
            create_health_app(health, redis),
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
    )
    await server.serve()
