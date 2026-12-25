"""The advice loop also keeps the playbook record; the two jobs fail separately."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.settings import Settings
from quant_signal.workers import advice as worker

EVENING = datetime(2026, 12, 18, 20, tzinfo=ZoneInfo("Asia/Taipei"))


class Harness:
    def __init__(
        self,
        monkeypatch,
        *,
        advice_error=None,
        ledger_error=None,
        mirror_error=None,
        enabled=True,
        review=True,
        paper=True,
    ):
        self.calls: list[str] = []
        self.sessions = 0
        harness = self

        class Reconciler:
            def __init__(self, repository):
                pass

            async def run(self, now):
                harness.calls.append("advice")
                if advice_error:
                    raise advice_error
                return "ok"

        class Service:
            def __init__(self, repository):
                pass

            async def build_day(self, now):
                harness.calls.append("build")
                return []

        class Ledger:
            def __init__(self, repository):
                pass

            async def run(self, days, *, now):
                harness.calls.append("ledger")
                if ledger_error:
                    raise ledger_error
                return type("Stats", (), {"changed": True})()

        class Mirror:
            def __init__(self, repository, settings, clock):
                harness.clock = clock

            async def run(self, now):
                harness.calls.append("mirror")
                harness.mirror_time = now
                if mirror_error:
                    raise mirror_error
                return "ok"

        monkeypatch.setattr(worker, "PlaybookPaperMirror", Mirror)
        monkeypatch.setattr(worker, "AdviceReconciler", Reconciler)
        monkeypatch.setattr(worker, "PlaybookService", Service)
        monkeypatch.setattr(worker, "PlaybookLedger", Ledger)
        monkeypatch.setattr(
            worker,
            "get_settings",
            lambda: Settings(
                _env_file=None,
                playbook_enabled=enabled,
                advice_review_enabled=review,
                playbook_paper_enabled=paper,
            ),
        )

    @asynccontextmanager
    async def open_repo(self):
        self.sessions += 1
        yield MemoryQuantRepository()

    async def tick(self, now=EVENING):
        return await worker.tick(now, open_repo=self.open_repo)


async def test_the_record_follows_the_advice_review_and_the_day_is_written_again(monkeypatch):
    harness = Harness(monkeypatch)
    assert await harness.tick()
    assert harness.calls == ["advice", "build", "ledger", "build", "mirror"]
    assert harness.sessions == 3


@pytest.mark.parametrize("which", ["advice_error", "ledger_error", "mirror_error"])
async def test_one_job_failing_leaves_the_other_running(monkeypatch, which, caplog):
    harness = Harness(monkeypatch, **{which: RuntimeError("boom")})
    assert await harness.tick()
    assert "advice" in harness.calls and "ledger" in harness.calls
    assert harness.calls[-1] == "mirror"
    assert "failed" in caplog.text


async def test_switched_off_the_playbook_is_not_touched(monkeypatch):
    harness = Harness(monkeypatch, enabled=False)
    await harness.tick()
    assert harness.calls == ["advice"]


async def test_the_playbook_runs_without_the_advice_review(monkeypatch):
    harness = Harness(monkeypatch, review=False)
    await harness.tick()
    assert harness.calls == ["build", "ledger", "build", "mirror"]


async def test_the_paper_mirror_has_its_own_switch(monkeypatch):
    harness = Harness(monkeypatch, paper=False)
    await harness.tick()
    assert "mirror" not in harness.calls and harness.sessions == 2


async def test_the_mirror_goes_by_the_time_the_jobs_before_it_took(monkeypatch):
    harness = Harness(monkeypatch)
    moments = [EVENING.replace(hour=8, minute=58), EVENING.replace(hour=9, minute=5)]

    class Watch(datetime):
        @classmethod
        def now(cls, tz=None):
            return moments[1 if "ledger" in harness.calls else 0]

    monkeypatch.setattr(worker, "datetime", Watch)
    assert await worker.tick(open_repo=harness.open_repo)
    assert harness.mirror_time == harness.clock() == moments[1]


async def test_nothing_runs_while_the_market_is_open(monkeypatch):
    harness = Harness(monkeypatch)
    assert not await harness.tick(EVENING.replace(hour=10))
    assert harness.calls == []
