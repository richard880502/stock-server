"""Record every piece of AI advice as it was given (the "AI 成績單" input side).

The hooks sit next to the advice routes, MCP tools and the proposal service. Recording must
never break or slow the advice itself: every method here catches storage errors, logs a
warning and returns ``None``. No proposal sizing, cash or account data is ever stored.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from quant_signal.application.advice_ports import AdviceRepository
from quant_signal.application.llm_analysis import (
    DEBATE_PROMPT_VERSION,
    PROMPT_VERSION,
    STREAM_GUIDANCE_PROMPT_VERSION,
)
from quant_signal.domain.advice import (
    HEADLINE_LIMIT,
    TEXT_LIMIT,
    AdviceChannel,
    AdviceRecord,
    AdviceStance,
    proposal_stance,
)
from quant_signal.domain.models import DebateAnalysisReport, LLMAnalysisReport

log = logging.getLogger(__name__)

EVIDENCE_MAX_BYTES = 120_000
# Keys that hold long series (backtest curves and trade lists): dropped first.
BULKY_KEYS = frozenset({"equity_curve", "buy_hold_curve", "transactions"})
# Any other list longer than this is treated as a series and dropped as well.
LONG_LIST = 120
# A day with two or more later market sessions is a look back, not "today's" advice.
BACKDATED_SESSIONS = 2

_STANCE_WORDS: dict[str, AdviceStance] = {
    "偏多": "bullish",
    "中性": "neutral",
    "謹慎": "cautious",
    "偏空": "bearish",
}
_STANCE_LINE = re.compile(r"^\s*立場\s*[:：]\s*(偏多|中性|謹慎|偏空)\s*[。.]?\s*$")
_MARKDOWN_PREFIX = re.compile(r"^[\s#>*\-+`_]+")
_MARKDOWN_SUFFIX = re.compile(r"[\s*`_]+$")


def parse_stance_line(text: str) -> tuple[str, AdviceStance | None]:
    """Split the final ``立場：…`` line off a streamed guide.

    Tolerates a full- or half-width colon and spaces around the line. Returns the text
    without that line (trailing blank space removed) and the stance, or the text unchanged
    and ``None`` when the last non-empty line is not a stance line.
    """
    lines = text.rstrip().split("\n")
    if not lines or not lines[-1].strip():
        return text, None
    match = _STANCE_LINE.match(lines[-1])
    if match is None:
        return text, None
    return "\n".join(lines[:-1]).rstrip(), _STANCE_WORDS[match.group(1)]


def _drop_series(value: Any) -> Any:
    """A copy of ``value`` without the bulky series."""
    if isinstance(value, dict):
        return {
            key: _drop_series(item)
            for key, item in value.items()
            if key not in BULKY_KEYS and not (isinstance(item, list) and len(item) > LONG_LIST)
        }
    if isinstance(value, list):
        return [_drop_series(item) for item in value]
    return value


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def trim_evidence(payload: dict[str, Any], max_bytes: int = EVIDENCE_MAX_BYTES) -> dict[str, Any]:
    """The payload the model was shown, without bulky series and within ``max_bytes``.

    Series (backtest equity curves, trade lists, any very long list) go first. When the
    result is still too large only the top-level key names are kept, flagged as truncated.
    The input is never modified.
    """
    trimmed = _drop_series(payload)
    if _json_size(trimmed) <= max_bytes:
        return trimmed
    return {"truncated": True, "keys": sorted(payload)}


def headline_of(text: str) -> str:
    """The first non-empty line of ``text`` without markdown markers, cut to the limit."""
    for line in text.splitlines():
        cleaned = _MARKDOWN_SUFFIX.sub("", _MARKDOWN_PREFIX.sub("", line)).strip()
        if cleaned:
            return cleaned[:HEADLINE_LIMIT]
    return ""


class AdviceRecorder:
    """Builds and stores ``AdviceRecord`` rows; every public method is failure-safe."""

    def __init__(self, repository: AdviceRepository) -> None:
        self.repository = repository

    async def record_guide_text(
        self,
        *,
        symbol: str,
        as_of: date,
        model: str,
        text: str,
        payload: dict[str, Any],
        channel: AdviceChannel = "web",
        user_id: UUID | None = None,
    ) -> UUID | None:
        """The streamed guide: the full text, the stance from its last line."""
        try:
            body, stance = parse_stance_line(text)
            return await self._save(
                kind="guide",
                symbol=symbol,
                as_of=as_of,
                model=model,
                prompt_version=STREAM_GUIDANCE_PROMPT_VERSION,
                stance=stance,
                headline=headline_of(body),
                text=body,
                payload=payload,
                channel=channel,
                user_id=user_id,
            )
        except Exception:
            log.warning("could not record streamed guide for %s", symbol, exc_info=True)
            return None

    async def record_report(
        self,
        report: LLMAnalysisReport,
        *,
        payload: dict[str, Any],
        channel: AdviceChannel = "web",
        user_id: UUID | None = None,
    ) -> UUID | None:
        """The structured guide."""
        try:
            return await self._save(
                kind="guide",
                symbol=report.symbol,
                as_of=report.as_of,
                model=report.model,
                prompt_version=report.prompt_version or PROMPT_VERSION,
                stance=report.judgement.stance,
                headline=report.judgement.headline,
                text=report.judgement.operation_guide,
                payload=payload,
                channel=channel,
                user_id=user_id,
            )
        except Exception:
            log.warning("could not record guide for %s", report.symbol, exc_info=True)
            return None

    async def record_debate(
        self,
        report: DebateAnalysisReport,
        *,
        payload: dict[str, Any],
        channel: AdviceChannel = "web",
        user_id: UUID | None = None,
    ) -> UUID | None:
        """The bull/bear debate: the final judgement is the advice."""
        try:
            return await self._save(
                kind="debate",
                symbol=report.symbol,
                as_of=report.as_of,
                model=report.model,
                judge_model=report.judge_model,
                prompt_version=report.prompt_version or DEBATE_PROMPT_VERSION,
                stance=report.judgement.stance,
                headline=report.judgement.headline,
                text=report.judgement.operation_guide,
                payload=payload,
                channel=channel,
                user_id=user_id,
                data_sufficient=report.data_sufficient,
            )
        except Exception:
            log.warning("could not record debate for %s", report.symbol, exc_info=True)
            return None

    async def record_proposal(
        self,
        *,
        proposal_id: UUID,
        symbol: str,
        name: str,
        as_of: date,
        model: str,
        prompt_version: str,
        action: str,
        headline: str,
        rationale: str,
        entry_price: float | None,
        stop_loss: float | None,
        take_profit: float | None,
        horizon_days: int | None,
        confidence: str | None,
        data_sufficient: bool,
        payload: dict[str, Any],
        user_id: UUID | None = None,
    ) -> UUID | None:
        """A paper-trade proposal. ``payload`` must already be free of account data."""
        try:
            return await self._save(
                kind="proposal",
                symbol=symbol,
                name=name,
                as_of=as_of,
                model=model,
                prompt_version=prompt_version,
                stance=proposal_stance(action),
                headline=headline,
                text=rationale,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                horizon_days=horizon_days,
                confidence=confidence,
                data_sufficient=data_sufficient,
                source_id=proposal_id,
                payload=payload,
                channel="web",
                user_id=user_id,
            )
        except Exception:
            log.warning("could not record proposal for %s", symbol, exc_info=True)
            return None

    async def _save(
        self,
        *,
        symbol: str,
        as_of: date,
        payload: dict[str, Any],
        headline: str,
        text: str,
        **fields: Any,
    ) -> UUID:
        signal = payload.get("symbol_signal")
        signal = signal if isinstance(signal, dict) else {}
        evidence = trim_evidence(payload)
        record = AdviceRecord(
            id=uuid4(),
            symbol=symbol,
            as_of=as_of,
            created_at=datetime.now(UTC),
            headline=headline[:HEADLINE_LIMIT],
            text=text[:TEXT_LIMIT],
            signal_action=_text_or_none(signal.get("action")),
            signal_score=_number_or_none(signal.get("score")),
            regime=_text_or_none(signal.get("regime")),
            backdated=await self._is_backdated(as_of),
            evidence=evidence,
            evidence_bytes=_json_size(evidence),
            **fields,
        )
        await self.repository.save_advice(record)
        return record.id

    async def _is_backdated(self, as_of: date) -> bool:
        """True when two or more market sessions already exist after ``as_of``."""
        try:
            dates = await self.repository.list_market_trading_dates(  # type: ignore[attr-defined]
                None, as_of=None, limit=BACKDATED_SESSIONS
            )
        except Exception:
            log.warning("market calendar unavailable; advice not marked backdated", exc_info=True)
            return False
        return len([day for day in dates if day > as_of]) >= BACKDATED_SESSIONS


def _text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _number_or_none(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None
