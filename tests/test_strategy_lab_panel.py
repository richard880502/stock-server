"""The factor study stores each sample date's snapshot; the strategy lab reads them."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from strategy_lab_support import ranked_market, studied_market, study_service

from quant_signal.application import factor_study_inputs
from quant_signal.application.factor_study import FactorStudyService, study_due
from quant_signal.application.screener import ScreenerSnapshotService
from quant_signal.application.strategy_lab import panel_state
from quant_signal.quant.screener import VERSION
from quant_signal.quant.strategy_panel import decode_day


async def test_a_run_stores_one_snapshot_per_sample_date_under_its_report_id() -> None:
    repo, report = await studied_market()
    days = await repo.panel_days(report.id)
    assert len(days) == report.params.sample_dates
    assert days[0] == report.params.first_day and days[-1] == report.params.last_day
    assert list(repo.panel_store) == [(report.id, day) for day in days]
    version, count, payload, _at = repo.panel_store[(report.id, days[-1])]
    rows = decode_day(payload)
    assert version == VERSION and count == len(rows) == 60
    assert {row.symbol for row in rows} >= {"1000.TWO", "1001.TW"}
    state = await panel_state(repo)
    assert state.available and state.batch == report.id


async def test_the_next_finished_run_replaces_the_stored_days() -> None:
    repo, first = await studied_market()
    second = await study_service(repo).run()
    assert second is not None and second.id != first.id
    assert {batch for batch, _ in repo.panel_store} == {second.id}
    assert await repo.panel_day_count(first.id) == 0


async def test_a_run_that_stops_midway_publishes_nothing_and_is_cleaned_up_later(
    monkeypatch,
) -> None:
    repo, first = await studied_market()
    # snapshots are built another way now, so none of the stored ones can be kept
    monkeypatch.setattr(factor_study_inputs, "SNAPSHOT_REVISION", 99)
    stops = iter([False, False, True])
    stopped = FactorStudyService(
        repo,
        ScreenerSnapshotService(repo),
        clock=lambda: datetime(2027, 1, 2, tzinfo=UTC),
        should_stop=lambda: next(stops, True),
    )
    assert await stopped.run() is None
    batches = {batch for batch, _ in repo.panel_store}
    assert first.id in batches and len(batches) == 2  # the unpublished batch is left behind
    leftover = (batches - {first.id}).pop()
    assert 0 < await repo.panel_day_count(leftover) < first.params.sample_dates
    # readers only look at the newest stored report's batch
    state = await panel_state(repo)
    assert state.available and state.batch == first.id
    finished = await study_service(repo).run()
    assert finished is not None
    assert {batch for batch, _ in repo.panel_store} == {finished.id}


async def test_a_report_without_all_its_days_is_not_a_panel() -> None:
    repo, report = await studied_market()
    days = await repo.panel_days(report.id)
    del repo.panel_store[(report.id, days[0])]
    assert (await panel_state(repo)).available is False
    empty = await ranked_market()
    assert (await panel_state(empty)).available is False  # no report at all


async def test_the_study_is_due_when_the_newest_report_has_no_panel_days() -> None:
    repo, report = await studied_market()
    assert await study_due(repo) is False
    await repo.prune_panel(uuid4())
    assert await study_due(repo) is True  # a report stored before the lab existed
