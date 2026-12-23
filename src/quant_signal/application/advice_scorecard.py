"""Turn scored AI advice into scorecard groups.

Pure functions only: no I/O, no async. The caller joins advice records with their final
outcomes and hands the flat ``ScoredSample`` rows in here; everything below is arithmetic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from quant_signal.domain.advice import (
    MIN_RATE_SAMPLES,
    AdviceRecord,
    ReviewGroup,
    signal_direction,
    stance_direction,
)

GroupField = Literal["kind", "prompt_version", "regime", "stance"]

# Rates and averages are shown with four decimals; counts stay exact.
ROUND_DIGITS = 4

# Group key used when the grouped field has no value.
UNKNOWN_KEY = "unknown"


@dataclass(frozen=True)
class ScoredSample:
    """One advice record joined with its final outcome at one horizon."""

    kind: str
    prompt_version: str
    regime: str | None
    stance: str | None
    signal_action: str | None
    return_pct: float
    excess_pct: float | None
    first_hit: str | None  # "stop" | "target" | "both" | None
    has_levels: bool  # the advice gave a stop or a target


def _round(value: float) -> float:
    return round(value, ROUND_DIGITS)


def _mean(values: Sequence[float]) -> float | None:
    """Mean of ``values``, None below ``MIN_RATE_SAMPLES`` of them."""
    if len(values) < MIN_RATE_SAMPLES:
        return None
    return _round(sum(values) / len(values))


def _rate(hits: int, total: int) -> float | None:
    """``hits / total`` as 0-1, None below ``MIN_RATE_SAMPLES`` scored."""
    if total < MIN_RATE_SAMPLES:
        return None
    return _round(hits / total)


def _is_directional(direction: int | None) -> bool:
    """True when the advice took a side: +1 up, -1 down."""
    return direction in (1, -1)


def summarize(key: str, samples: Sequence[ScoredSample]) -> ReviewGroup:
    """Scorecard figures for one slice of samples, keyed by ``key``.

    Returns are averaged per side, so the rise of a stock the advice said to avoid never
    counts in favour of the advice. The quant signal is compared with the AI only on the
    samples where both took a side, which gives the two rates the same denominator.
    """
    bullish_returns: list[float] = []
    bearish_returns: list[float] = []
    directional_excesses: list[float] = []
    hits = 0
    paired = 0
    paired_hits = 0
    signal_hits = 0

    for sample in samples:
        direction = stance_direction(sample.stance)
        if not _is_directional(direction):
            continue
        side = bullish_returns if direction == 1 else bearish_returns
        side.append(sample.return_pct)
        # Strictly positive: a flat stock is not a hit for either side.
        hit = direction * sample.return_pct > 0
        hits += hit
        if sample.excess_pct is not None:
            directional_excesses.append(direction * sample.excess_pct)

        signal_dir = signal_direction(sample.signal_action)
        if _is_directional(signal_dir):
            paired += 1
            paired_hits += hit
            signal_hits += signal_dir * sample.return_pct > 0

    directional = len(bullish_returns) + len(bearish_returns)
    return ReviewGroup(
        key=key,
        count=len(samples),
        directional=directional,
        hits=hits,
        hit_rate=_rate(hits, directional),
        bullish=len(bullish_returns),
        bullish_avg_return_pct=_mean(bullish_returns),
        bearish=len(bearish_returns),
        bearish_avg_return_pct=_mean(bearish_returns),
        directional_excess_count=len(directional_excesses),
        avg_directional_excess_pct=_mean(directional_excesses),
        paired=paired,
        paired_hits=paired_hits,
        paired_hit_rate=_rate(paired_hits, paired),
        signal_hits=signal_hits,
        signal_hit_rate=_rate(signal_hits, paired),
        with_levels=sum(1 for sample in samples if sample.has_levels),
        target_first=sum(1 for sample in samples if sample.first_hit == "target"),
        stop_first=sum(1 for sample in samples if sample.first_hit in ("stop", "both")),
    )


def group_by(samples: Sequence[ScoredSample], field: GroupField) -> list[ReviewGroup]:
    """One group per distinct value of ``field``; a missing value is grouped as "unknown".

    Sorted by ``count`` descending, then by key ascending.
    """
    buckets: dict[str, list[ScoredSample]] = {}
    for sample in samples:
        value = getattr(sample, field)
        key = UNKNOWN_KEY if value is None else str(value)
        buckets.setdefault(key, []).append(sample)
    groups = [summarize(key, rows) for key, rows in buckets.items()]
    groups.sort(key=lambda group: (-group.count, group.key))
    return groups


def eligible(record: AdviceRecord) -> bool:
    """True when the record may be scored: not backdated and the data was sufficient."""
    return not record.backdated and record.data_sufficient


def _recency(record: AdviceRecord) -> tuple[datetime, str]:
    """Newest wins: ``created_at`` first, the id only breaks a tie."""
    return (record.created_at, str(record.id))


def _order(record: AdviceRecord) -> tuple[date, datetime, str]:
    return (record.as_of, record.created_at, str(record.id))


def latest_per_sample_key(
    records: Sequence[AdviceRecord], entry_dates: Mapping[UUID, date] | None = None
) -> list[AdviceRecord]:
    """Keep one record per ``(kind, symbol, day, prompt_version, model)``.

    Users often regenerate advice for the same stock and day; only the newest of those is
    scored. ``day`` is the record's entry session from ``entry_dates`` when given there (a
    Friday-evening and a Saturday request are the same moment), else its ``as_of``. The
    result is sorted by ``(as_of, created_at, str(id))`` ascending.
    """
    days = entry_dates or {}
    newest: dict[tuple[str, str, date, str, str], AdviceRecord] = {}
    for record in records:
        day = days.get(record.id, record.as_of)
        key = (record.kind, record.symbol, day, record.prompt_version, record.model)
        current = newest.get(key)
        if current is None or _recency(record) > _recency(current):
            newest[key] = record
    return sorted(newest.values(), key=_order)
