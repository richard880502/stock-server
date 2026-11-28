"""Attention and tone arithmetic for the media layer (pure, no I/O).

Attention is how unusual today's headline count is against the symbol's *own* trailing
baseline. Tone is the balance of classified headlines. Both are context, never a signal.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from quant_signal.domain.media import MIN_TONE_SAMPLE, AttentionLevel, MediaAttention, ToneLabel

BASELINE_TRADING_DAYS = 20
# Fewer baseline days than this and there is no honest "unusual": the level is unknown.
MIN_BASELINE_DAYS = 5
# A baseline that never moves (e.g. always 0) must not make a single article "infinitely"
# unusual: the spread is floored at one article a day.
STD_FLOOR = 1.0
Z_CAP = 10.0
HIGH_Z = 2.0
LOW_Z = -1.5
# "high" needs at least this many headlines today, whatever the z: two articles are not a surge.
HIGH_MIN_COUNT = 3
# "low" is only meaningful when the baseline had real coverage to fall away from.
LOW_MIN_BASELINE_MEAN = 3.0
TONE_THRESHOLD = 0.2


def attention(today: int, baseline: Sequence[int]) -> MediaAttention:
    """z of ``today`` against ``baseline`` (daily counts of the trailing trading days).

    Fewer than 5 baseline days: level ``unknown`` and no z. A flat baseline uses a spread
    of 1; z is capped at +-10 for display.
    """
    days = len(baseline)
    if days < MIN_BASELINE_DAYS:
        return MediaAttention(baseline_days=days, level="unknown")
    mean = sum(baseline) / days
    variance = sum((value - mean) ** 2 for value in baseline) / days
    spread = max(math.sqrt(variance), STD_FLOOR)
    z = max(-Z_CAP, min(Z_CAP, (today - mean) / spread))
    level: AttentionLevel = "normal"
    if z >= HIGH_Z and today >= HIGH_MIN_COUNT:
        level = "high"
    elif z <= LOW_Z and mean >= LOW_MIN_BASELINE_MEAN:
        level = "low"
    return MediaAttention(
        z=round(z, 2), baseline_mean=round(mean, 2), baseline_days=days, level=level
    )


def tone(bullish: int, bearish: int, neutral: int) -> tuple[float | None, ToneLabel | None, int]:
    """``(balance, label, sample)``; balance and label are ``None`` under 5 classified items."""
    sample = bullish + bearish + neutral
    if sample < MIN_TONE_SAMPLE:
        return None, None, sample
    balance = round((bullish - bearish) / sample, 2)
    if balance >= TONE_THRESHOLD:
        return balance, "偏多", sample
    if balance <= -TONE_THRESHOLD:
        return balance, "偏空", sample
    return balance, "中性", sample
