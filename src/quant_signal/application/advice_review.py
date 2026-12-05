"""Read side of the AI scorecard: the summary, the record list and one record's detail.

Responses are built from the response models in ``domain/advice.py`` only, so ``user_id``
never leaves the server.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from uuid import UUID

from quant_signal.application.advice_ports import AdviceRepository
from quant_signal.application.advice_scorecard import (
    ScoredSample,
    eligible,
    group_by,
    latest_per_sample_key,
    summarize,
)
from quant_signal.domain.advice import (
    AdviceOutcome,
    AdviceRecord,
    ReviewRecord,
    ReviewRecordDetail,
    ReviewRecordPage,
    ReviewSummary,
)

MAX_SUMMARY_RECORDS = 5000
PAGE_SIZE = 500
OUTCOME_BATCH = 500

_LIST_FIELDS = set(ReviewRecord.model_fields)
_DETAIL_FIELDS = set(ReviewRecordDetail.model_fields)


def _record_fields(record: AdviceRecord, fields: set[str]) -> dict:
    return {name: getattr(record, name) for name in fields if name != "outcomes"}


def to_review_record(record: AdviceRecord, outcomes: list[AdviceOutcome]) -> ReviewRecord:
    return ReviewRecord(**_record_fields(record, _LIST_FIELDS), outcomes=outcomes)


def to_review_detail(record: AdviceRecord, outcomes: list[AdviceOutcome]) -> ReviewRecordDetail:
    return ReviewRecordDetail(**_record_fields(record, _DETAIL_FIELDS), outcomes=outcomes)


class AdviceReviewService:
    def __init__(self, repository: AdviceRepository) -> None:
        self.repository = repository

    async def _outcomes_by_advice(self, ids: list[UUID]) -> dict[UUID, list[AdviceOutcome]]:
        found: dict[UUID, list[AdviceOutcome]] = defaultdict(list)
        for start in range(0, len(ids), OUTCOME_BATCH):
            batch = ids[start : start + OUTCOME_BATCH]
            for outcome in await self.repository.list_advice_outcomes(batch):
                found[outcome.advice_id].append(outcome)
        return found

    async def _load_records(
        self, *, since: date, kind: str | None
    ) -> tuple[list[AdviceRecord], int]:
        """Every record since ``since`` (capped), and the stored total."""
        records: list[AdviceRecord] = []
        total = 0
        while len(records) < MAX_SUMMARY_RECORDS:
            limit = min(PAGE_SIZE, MAX_SUMMARY_RECORDS - len(records))
            page, total = await self.repository.list_advice(
                since=since, kind=kind, limit=limit, offset=len(records)
            )
            records.extend(page)
            if not page or len(records) >= total:
                break
        return records, total

    async def summary(
        self, *, horizon: int, days: int, kind: str | None, today: date
    ) -> ReviewSummary:
        records, total = await self._load_records(since=today - timedelta(days=days), kind=kind)
        samples = latest_per_sample_key(records)
        outcomes = await self._outcomes_by_advice([record.id for record in samples])

        scored: list[ScoredSample] = []
        pending = 0
        excluded = 0
        for record in samples:
            if not eligible(record):
                excluded += 1
                continue
            outcome = next(
                (o for o in outcomes.get(record.id, []) if o.horizon == horizon and o.final),
                None,
            )
            if outcome is None:
                pending += 1
            elif outcome.corporate_action:
                excluded += 1
            else:
                scored.append(_sample(record, outcome))

        return ReviewSummary(
            horizon=horizon,
            days=days,
            total_records=total,
            scored=len(scored),
            pending=pending,
            excluded=excluded,
            overall=summarize("all", scored),
            by_kind=group_by(scored, "kind"),
            by_prompt_version=group_by(scored, "prompt_version"),
            by_regime=group_by(scored, "regime"),
            by_stance=group_by(scored, "stance"),
        )

    async def records(
        self, *, kind: str | None, symbol: str | None, limit: int, offset: int
    ) -> ReviewRecordPage:
        records, total = await self.repository.list_advice(
            kind=kind, symbol=symbol, limit=limit, offset=offset
        )
        outcomes = await self._outcomes_by_advice([record.id for record in records])
        return ReviewRecordPage(
            items=[to_review_record(record, outcomes.get(record.id, [])) for record in records],
            total=total,
        )

    async def detail(self, advice_id: UUID) -> ReviewRecordDetail | None:
        record = await self.repository.get_advice(advice_id)
        if record is None:
            return None
        outcomes = await self._outcomes_by_advice([record.id])
        return to_review_detail(record, outcomes.get(record.id, []))


def _sample(record: AdviceRecord, outcome: AdviceOutcome) -> ScoredSample:
    return ScoredSample(
        kind=record.kind,
        prompt_version=record.prompt_version,
        regime=record.regime,
        stance=record.stance,
        signal_action=record.signal_action,
        return_pct=outcome.return_pct,
        excess_pct=outcome.excess_pct,
        first_hit=outcome.first_hit,
        has_levels=record.stop_loss is not None or record.take_profit is not None,
    )
