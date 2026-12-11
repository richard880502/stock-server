import asyncio
import signal
import sys
from collections import Counter
from types import SimpleNamespace

import pytest

from quant_signal.workers import quote_health, quotes


async def test_failed_logins_reap_each_process_and_back_off(monkeypatch):
    health = quote_health.QuoteHealth()
    spawn = asyncio.create_subprocess_exec
    status_codes = iter((1, 1, 1, 1, 1, 0))
    processes = []
    owners = []
    delays = []

    async def spawn_test_session(executable, mode, module, owner):
        assert (executable, mode, module) == (sys.executable, "-m", quotes.__name__)
        assert owner == health.owner == owners[-1]
        assert health.collector is None
        if processes:
            assert processes[-1].returncode is not None
        process = await spawn(executable, "-c", f"raise SystemExit({next(status_codes)})")
        processes.append(process)
        return process

    class Redis:
        lease = None

        async def eval(self, script, key_count, lock, state, owner):
            assert (key_count, lock, state) == (2, quotes.LOCK, quotes.HEALTH)
            if script == quotes.ACQUIRE:
                assert self.lease is None
                if not delays:
                    return 0  # Standby must stay alive without starting a child.
                self.lease = owner
                owners.append(owner)
                return 1
            assert script == quotes.RELEASE
            assert self.lease == owner
            assert health.owner is None
            assert health.collector is None
            assert processes[-1].returncode is not None
            self.lease = None
            return 1

    async def record_delay(delay):
        delays.append(delay)
        if len(delays) == 7:
            raise asyncio.CancelledError

    monkeypatch.setattr(
        quotes,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn_test_session, sleep=record_delay),
    )
    redis = Redis()
    with pytest.raises(asyncio.CancelledError):
        await quotes.supervise_sessions(redis, health)

    assert [process.returncode for process in processes] == [1, 1, 1, 1, 1, 0]
    assert len(set(owners)) == 6
    assert delays == [5, 10, 20, 40, 60, 60, 5]
    assert redis.lease is None


async def test_cancelling_session_terminates_and_reaps_the_child(monkeypatch):
    health = quote_health.QuoteHealth()
    spawn = asyncio.create_subprocess_exec
    started = asyncio.Event()
    process = None

    async def spawn_blocked_session(executable, *args):
        nonlocal process
        process = await spawn(executable, "-c", "import time; time.sleep(120)")
        started.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_blocked_session)
    task = asyncio.create_task(quotes.run_session_process("owner", health))
    async with asyncio.timeout(10):
        await started.wait()
        try:
            assert process is not None
            assert health.collector is process
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert process.returncode == -signal.SIGTERM
    assert health.collector is None


async def test_native_collector_threads_trigger_watchdog_exit(monkeypatch, caplog):
    samples = {1: Counter(ingest=8), 2: Counter(solace=quote_health.THREAD_LIMIT - 8)}
    actions = []

    class Collector:
        pid = 2
        returncode = None

        def kill(self):
            actions.append("kill")

        async def wait(self):
            actions.append("wait")
            self.returncode = -signal.SIGKILL
            return self.returncode

    class WatchdogExit(Exception):
        pass

    health = quote_health.QuoteHealth(collector=Collector())

    def exit_process(code):
        assert code == 1
        raise WatchdogExit

    async def sleep_before_exit(seconds):
        assert seconds == quote_health.THREAD_SAMPLE_SECONDS
        assert health.thread_limit_exceeded

    monkeypatch.setattr(quote_health, "native_thread_names", samples.__getitem__)
    monkeypatch.setattr(quote_health, "os", SimpleNamespace(getpid=lambda: 1, _exit=exit_process))
    monkeypatch.setattr(
        quote_health,
        "asyncio",
        SimpleNamespace(sleep=sleep_before_exit, wait_for=asyncio.wait_for),
    )
    with pytest.raises(WatchdogExit):
        await quote_health.monitor_threads(health)

    assert actions == ["kill", "wait"]
    assert health.threads >= quote_health.THREAD_LIMIT
    assert "solace" in caplog.text
