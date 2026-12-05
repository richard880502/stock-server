"""Read side of the AI scorecard: the summary, the record list and one record's detail.

Responses are built from the response models in ``domain/advice.py`` only, so ``user_id``
never leaves the server. Proposals are private to their owner in the list and the detail;
the summary aggregates everyone's records (no text, no identity).
"""

from __future__ import annotations

import logging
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
    ABANDON_AFTER_DAYS,
    AdviceOutcome,
    AdviceRecord,
    ReviewRecord,
    ReviewRecordDetail,
    ReviewRecordPage,
    ReviewSummary,
)

log = logging.getLogger(__name__)

MAX_SUMMARY_RECORDS = 20_000
# Kinds a caller sees in the list and the detail only when the record is their own.
OWNER_ONLY_KINDS: tuple[str, ...] = ("proposal",)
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
        if total > MAX_SUMMARY_RECORDS:
            log.warning(
                "AI scorecard look-back holds %d records; only the newest %d are summarised",
                total,
                MAX_SUMMARY_RECORDS,
            )
        return records, total

    async def summary(
        self, *, horizon: int, days: int, kind: str | None, today: date
    ) -> ReviewSummary:
        records, total = await self._load_records(since=today - timedelta(days=days), kind=kind)
        # Eligibility first: a later backdated re-run must not displace an earlier valid sample.
        candidates = [record for record in records if eligible(record)]
        excluded = len(records) - len(candidates)
        outcomes = await self._outcomes_by_advice([record.id for record in candidates])
        # Every horizon of a record shares one entry session; duplicates are dropped silently.
        entry_dates = {
            advice_id: found[0].entry_date for advice_id, found in outcomes.items() if found
        }
        samples = latest_per_sample_key(candidates, entry_dates)
        abandoned_before = today - timedelta(days=ABANDON_AFTER_DAYS)

        scored: list[ScoredSample] = []
        pending = 0
        for record in samples:
            outcome = next(
                (o for o in outcomes.get(record.id, []) if o.horizon == horizon and o.final),
                None,
            )
            if outcome is None:
                if record.as_of < abandoned_before:
                    excluded += 1  # the job no longer measures it: it will never resolve
                else:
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
        self,
        *,
        kind: str | None,
        symbol: str | None,
        limit: int,
        offset: int,
        viewer_id: UUID | None,
    ) -> ReviewRecordPage:
        """Newest first. Proposals only when they belong to ``viewer_id``."""
        records, total = await self.repository.list_advice(
            kind=kind,
            symbol=symbol,
            limit=limit,
            offset=offset,
            owner_only_kinds=OWNER_ONLY_KINDS,
            viewer_id=viewer_id,
        )
        outcomes = await self._outcomes_by_advice([record.id for record in records])
        return ReviewRecordPage(
            items=[to_review_record(record, outcomes.get(record.id, [])) for record in records],
            total=total,
        )

    async def detail(self, advice_id: UUID, *, viewer_id: UUID | None) -> ReviewRecordDetail | None:
        """One record, or None when it is missing or hidden from ``viewer_id``."""
        record = await self.repository.get_advice(advice_id)
        if record is None or not visible_to(record, viewer_id):
            return None
        outcomes = await self._outcomes_by_advice([record.id])
        return to_review_detail(record, outcomes.get(record.id, []))


def visible_to(record: AdviceRecord, viewer_id: UUID | None) -> bool:
    """The list's rule for one record: an owner-only kind needs a matching, known user."""
    if record.kind not in OWNER_ONLY_KINDS:
        return True
    return viewer_id is not None and record.user_id == viewer_id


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
