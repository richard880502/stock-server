"""The in-memory advice store must behave like the storage contract says."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from quant_signal.domain.advice import AdviceOutcome, AdviceRecord
from quant_signal.infrastructure.memory_advice import MemoryAdviceMixin


class Repo(MemoryAdviceMixin):
    pass


def make_record(**overrides: Any) -> AdviceRecord:
    base: dict[str, Any] = {
        "id": uuid4(),
        "kind": "guide",
        "symbol": "2330",
        "name": "台積電",
        "as_of": date(2024, 5, 1),
        "created_at": datetime(2024, 5, 1, 8, 0, tzinfo=UTC),
        "model": "test-model",
        "prompt_version": "v1",
        "stance": "bullish",
        "headline": "看多",
        "text": "理由",
        "evidence": {"symbol": "2330"},
        "evidence_bytes": 128,
    }
    base.update(overrides)
    return AdviceRecord(**base)


def make_outcome(advice_id: UUID, horizon: int, final: bool, **overrides: Any) -> AdviceOutcome:
    base: dict[str, Any] = {
        "advice_id": advice_id,
        "horizon": horizon,
        "final": final,
        "sessions": horizon if final else 3,
        "entry_date": date(2024, 5, 1),
        "entry_close": 100.0,
        "last_date": date(2024, 5, 20),
        "last_close": 110.0,
        "return_pct": 10.0,
        "max_gain_pct": 12.0,
        "max_drawdown_pct": -3.0,
        "evaluated_at": datetime(2024, 5, 20, 9, 0, tzinfo=UTC),
    }
    base.update(overrides)
    return AdviceOutcome(**base)


async def test_save_then_get_returns_the_evidence() -> None:
    repo = Repo()
    record = make_record(evidence={"symbol": "2330", "bars": [1, 2, 3]}, evidence_bytes=256)
    await repo.save_advice(record)
    record.evidence["bars"].append(4)  # editing the caller's record must not leak in

    loaded = await repo.get_advice(record.id)
    assert loaded is not None
    assert loaded.evidence == {"symbol": "2330", "bars": [1, 2, 3]}
    assert loaded.evidence_bytes == 256

    loaded.evidence["symbol"] = "changed"
    again = await repo.get_advice(record.id)
    assert again is not None
    assert again.evidence == {"symbol": "2330", "bars": [1, 2, 3]}


async def test_get_advice_returns_none_for_an_unknown_id() -> None:
    repo = Repo()
    assert await repo.get_advice(uuid4()) is None


async def test_save_advice_rejects_a_duplicate_id() -> None:
    repo = Repo()
    record = make_record(headline="first")
    await repo.save_advice(record)

    with pytest.raises(ValueError):
        await repo.save_advice(make_record(id=record.id, headline="second"))

    stored = await repo.get_advice(record.id)
    assert stored is not None
    assert stored.headline == "first"


async def test_list_advice_orders_newest_first() -> None:
    repo = Repo()
    same_time = datetime(2024, 5, 3, 8, 0, tzinfo=UTC)
    records = [
        make_record(
            id=UUID("11111111-1111-1111-1111-111111111111"),
            created_at=datetime(2024, 5, 1, 8, 0, tzinfo=UTC),
        ),
        make_record(
            id=UUID("22222222-2222-2222-2222-222222222222"),
            created_at=datetime(2024, 5, 2, 8, 0, tzinfo=UTC),
        ),
        make_record(id=UUID("33333333-3333-3333-3333-333333333333"), created_at=same_time),
        make_record(id=UUID("44444444-4444-4444-4444-444444444444"), created_at=same_time),
    ]
    for record in records:
        await repo.save_advice(record)

    page, total = await repo.list_advice(limit=10)
    assert total == 4
    assert [record.id for record in page] == [
        UUID("44444444-4444-4444-4444-444444444444"),
        UUID("33333333-3333-3333-3333-333333333333"),
        UUID("22222222-2222-2222-2222-222222222222"),
        UUID("11111111-1111-1111-1111-111111111111"),
    ]


async def test_list_advice_pages_after_counting() -> None:
    repo = Repo()
    for index in range(4):
        await repo.save_advice(
            make_record(
                id=UUID(f"00000000-0000-0000-0000-00000000000{index}"),
                created_at=datetime(2024, 5, 1 + index, 8, 0, tzinfo=UTC),
            )
        )

    page, total = await repo.list_advice(limit=2, offset=2)
    assert total == 4
    assert [record.id for record in page] == [
        UUID("00000000-0000-0000-0000-000000000001"),
        UUID("00000000-0000-0000-0000-000000000000"),
    ]


async def test_list_advice_filters_by_kind_symbol_and_since() -> None:
    repo = Repo()
    await repo.save_advice(make_record(kind="guide", symbol="aapl", as_of=date(2024, 5, 1)))
    await repo.save_advice(make_record(kind="debate", symbol="AAPL", as_of=date(2024, 5, 2)))
    await repo.save_advice(make_record(kind="proposal", symbol="msft", as_of=date(2024, 5, 3)))

    page, total = await repo.list_advice(kind="guide", limit=10)
    assert total == 1
    assert page[0].kind == "guide"

    page, total = await repo.list_advice(symbol="aapl", limit=10)
    assert total == 2
    assert {record.symbol for record in page} == {"aapl", "AAPL"}

    page, total = await repo.list_advice(symbol="AAPL", limit=10)
    assert total == 2

    page, total = await repo.list_advice(since=date(2024, 5, 2), limit=10)
    assert total == 2
    assert all(record.as_of >= date(2024, 5, 2) for record in page)

    page, total = await repo.list_advice(kind="guide", symbol="msft", limit=10)
    assert total == 0
    assert page == []


async def test_list_advice_drops_evidence_but_keeps_the_byte_count() -> None:
    repo = Repo()
    record = make_record(evidence={"bars": [1, 2, 3]}, evidence_bytes=999)
    await repo.save_advice(record)

    page, total = await repo.list_advice(limit=10)
    assert total == 1
    assert page[0].evidence is None
    assert page[0].evidence_bytes == 999

    page[0].headline = "changed"
    stored = await repo.get_advice(record.id)
    assert stored is not None
    assert stored.headline == record.headline


async def test_list_advice_awaiting_outcomes_picks_records_missing_a_final_row() -> None:
    repo = Repo()
    scored = make_record(
        id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"), as_of=date(2024, 5, 1)
    )
    partial = make_record(
        id=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"), as_of=date(2024, 4, 1)
    )
    untouched = make_record(
        id=UUID("cccccccc-cccc-cccc-cccc-cccccccccccc"), as_of=date(2024, 3, 1)
    )
    for record in (scored, partial, untouched):
        await repo.save_advice(record)
    await repo.upsert_advice_outcomes(
        [
            make_outcome(scored.id, 5, True),
            make_outcome(scored.id, 20, True),
            make_outcome(scored.id, 60, True),
            make_outcome(partial.id, 5, True),
            make_outcome(partial.id, 20, False),
        ]
    )

    page = await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=10)
    assert [record.id for record in page] == [
        untouched.id,
        partial.id,
    ]
    assert all(record.evidence is None for record in page)
    assert all(record.evidence_bytes == 128 for record in page)

    # A running (non-final) row still counts as missing.
    page = await repo.list_advice_awaiting_outcomes(horizons=(5, 20), limit=10)
    assert [record.id for record in page] == [untouched.id, partial.id]

    page = await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=10)
    assert [record.id for record in page] == [untouched.id]


async def test_list_advice_awaiting_outcomes_orders_oldest_first_and_honours_limit() -> None:
    repo = Repo()
    same_moment = datetime(2024, 5, 1, 8, 0, tzinfo=UTC)
    late = make_record(
        id=UUID("22222222-2222-2222-2222-222222222222"),
        as_of=date(2024, 5, 10),
        created_at=same_moment,
    )
    early = make_record(
        id=UUID("11111111-1111-1111-1111-111111111111"),
        as_of=date(2024, 1, 10),
        created_at=same_moment,
    )
    middle = make_record(
        id=UUID("33333333-3333-3333-3333-333333333333"),
        as_of=date(2024, 3, 10),
        created_at=datetime(2024, 3, 10, 9, 0, tzinfo=UTC),
    )
    for record in (late, early, middle):
        await repo.save_advice(record)

    page = await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=10)
    assert [record.id for record in page] == [early.id, middle.id, late.id]

    page = await repo.list_advice_awaiting_outcomes(horizons=(5, 20, 60), limit=1)
    assert [record.id for record in page] == [early.id]


async def test_set_advice_reference_close_updates_the_stored_record() -> None:
    repo = Repo()
    record = make_record()
    await repo.save_advice(record)

    await repo.set_advice_reference_close(record.id, 123.5)
    stored = await repo.get_advice(record.id)
    assert stored is not None
    assert stored.reference_close == 123.5

    await repo.set_advice_reference_close(uuid4(), 1.0)  # unknown id: a no-op
    assert len(repo.advice_records) == 1


async def test_upsert_advice_outcomes_replaces_a_running_row() -> None:
    repo = Repo()
    record = make_record()
    await repo.save_advice(record)

    await repo.upsert_advice_outcomes([make_outcome(record.id, 5, False, return_pct=1.0)])
    await repo.upsert_advice_outcomes([make_outcome(record.id, 5, True, return_pct=9.0)])

    outcomes = await repo.list_advice_outcomes([record.id])
    assert len(outcomes) == 1
    assert outcomes[0].final is True
    assert outcomes[0].return_pct == 9.0


async def test_upsert_advice_outcomes_keeps_a_stored_final_row() -> None:
    repo = Repo()
    record = make_record()
    await repo.save_advice(record)

    await repo.upsert_advice_outcomes([make_outcome(record.id, 5, True, return_pct=9.0)])
    await repo.upsert_advice_outcomes([make_outcome(record.id, 5, False, return_pct=1.0)])

    outcomes = await repo.list_advice_outcomes([record.id])
    assert len(outcomes) == 1
    assert outcomes[0].final is True
    assert outcomes[0].return_pct == 9.0


async def test_upsert_advice_outcomes_keys_by_horizon() -> None:
    repo = Repo()
    record = make_record()
    await repo.save_advice(record)

    await repo.upsert_advice_outcomes(
        [make_outcome(record.id, 5, True), make_outcome(record.id, 20, False)]
    )
    outcomes = await repo.list_advice_outcomes([record.id])
    assert [(outcome.horizon, outcome.final) for outcome in outcomes] == [(5, True), (20, False)]


async def test_upsert_advice_outcomes_rejects_an_unknown_advice() -> None:
    repo = Repo()
    record = make_record()
    await repo.save_advice(record)

    with pytest.raises(ValueError):
        await repo.upsert_advice_outcomes(
            [make_outcome(record.id, 5, True), make_outcome(uuid4(), 5, True)]
        )

    assert await repo.list_advice_outcomes([record.id]) == []


async def test_list_advice_outcomes_orders_by_advice_then_horizon() -> None:
    repo = Repo()
    first = make_record(id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"))
    second = make_record(id=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"))
    await repo.save_advice(first)
    await repo.save_advice(second)
    await repo.upsert_advice_outcomes(
        [
            make_outcome(second.id, 60, True),
            make_outcome(first.id, 20, True),
            make_outcome(first.id, 5, True),
            make_outcome(second.id, 5, True),
        ]
    )

    outcomes = await repo.list_advice_outcomes([first.id, second.id])
    assert [(outcome.advice_id, outcome.horizon) for outcome in outcomes] == [
        (first.id, 5),
        (first.id, 20),
        (second.id, 5),
        (second.id, 60),
    ]
    assert await repo.list_advice_outcomes([uuid4()]) == []


async def test_list_advice_awaiting_outcomes_pages_with_a_keyset_cursor() -> None:
    repo = Repo()
    moment = datetime(2024, 5, 1, 8, 0, tzinfo=UTC)
    records = [
        make_record(id=UUID(f"{n}0000000-0000-0000-0000-000000000000"), created_at=moment)
        for n in range(1, 5)
    ] + [make_record(as_of=date(2024, 5, 2), created_at=moment)]
    for record in records:
        await repo.save_advice(record)

    first = await repo.list_advice_awaiting_outcomes(horizons=(5,), limit=2)
    last = first[-1]
    second = await repo.list_advice_awaiting_outcomes(
        horizons=(5,), limit=2, after=(last.as_of, last.created_at, last.id)
    )
    last = second[-1]
    third = await repo.list_advice_awaiting_outcomes(
        horizons=(5,), limit=2, after=(last.as_of, last.created_at, last.id)
    )

    assert [r.id for r in first + second + third] == [r.id for r in records]
    assert len(third) == 1


async def test_list_advice_awaiting_outcomes_filters_on_since() -> None:
    repo = Repo()
    old = make_record(as_of=date(2024, 1, 1))
    new = make_record(as_of=date(2024, 5, 1))
    for record in (old, new):
        await repo.save_advice(record)

    page = await repo.list_advice_awaiting_outcomes(
        horizons=(5,), limit=10, since=date(2024, 5, 1)
    )

    assert [r.id for r in page] == [new.id]


async def test_list_advice_hides_owner_only_kinds_from_everyone_else() -> None:
    repo = Repo()
    me, other = uuid4(), uuid4()
    guide = make_record(kind="guide", user_id=other)
    mine = make_record(kind="proposal", user_id=me)
    theirs = make_record(kind="proposal", user_id=other)
    orphan = make_record(kind="proposal", user_id=None)
    for record in (guide, mine, theirs, orphan):
        await repo.save_advice(record)

    def ids(page):
        return {r.id for r in page}

    page, total = await repo.list_advice(limit=10, owner_only_kinds=("proposal",), viewer_id=me)
    assert ids(page) == {guide.id, mine.id} and total == 2
    page, total = await repo.list_advice(limit=10, owner_only_kinds=("proposal",))
    assert ids(page) == {guide.id} and total == 1  # no viewer: no proposals, not even orphans
    page, total = await repo.list_advice(limit=10)
    assert total == 4  # no owner-only kinds: everything
