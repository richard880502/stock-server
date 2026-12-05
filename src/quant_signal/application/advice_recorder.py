"""Record every piece of AI advice as it was given (the "AI 成績單" input side).

The hooks sit next to the advice routes, MCP tools and the proposal service. Recording must
never break or slow the advice itself: every method here catches storage errors, logs a
warning and returns ``None``. No proposal sizing, cash or account data is ever stored.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from quant_signal.application.advice_ports import AdviceRepository
from quant_signal.application.llm_analysis import (
    DEBATE_PROMPT_VERSION,
    PROMPT_VERSION,
    STREAM_GUIDANCE_PROMPT_VERSION,
    TAIPEI,
)
from quant_signal.domain.advice import (
    HEADLINE_LIMIT,
    TEXT_LIMIT,
    AdviceChannel,
    AdviceRecord,
    AdviceStance,
    proposal_stance,
)
from quant_signal.domain.etf import is_etf_symbol
from quant_signal.domain.models import DebateAnalysisReport, LLMAnalysisReport

log = logging.getLogger(__name__)

EVIDENCE_MAX_BYTES = 120_000
# Keys that hold long series (backtest curves and trade lists): dropped first.
BULKY_KEYS = frozenset({"equity_curve", "buy_hold_curve", "transactions"})
# Any other list longer than this is treated as a series and dropped as well.
LONG_LIST = 120
# A day with two or more later market sessions is a look back, not "today's" advice.
BACKDATED_SESSIONS = 2
# Market data from the demo generator: advice built on it is not scored.
SYNTHETIC_SOURCE = "synthetic_demo"
# The stance line is looked for among this many last non-empty lines (a disclaimer may
# follow it).
STANCE_SCAN_LINES = 3

_STANCE_WORDS: dict[str, AdviceStance] = {
    "偏多": "bullish",
    "中性": "neutral",
    "謹慎": "cautious",
    "偏空": "bearish",
}
# After the markers are stripped: starts with 立場, ends with the stance word, and what lies
# between is short and holds no sentence break (so a reasoning sentence does not count).
_STANCE_LINE = re.compile(r"^立場(?P<between>[^，,；;。]{0,20}?)(?P<word>偏多|中性|謹慎|偏空)$")
_STANCE_PAIRS = (("【", "】"), ("[", "]"), ("「", "」"))
_STANCE_NOTE = re.compile(r"\s*[（(][^（）()]*[）)]$")  # a trailing "（短線）"
_STANCE_EDGES = " \t\r\u3000*_`"
_STANCE_END_PUNCTUATION = "。.！!"
_MARKDOWN_PREFIX = re.compile(r"^[\s#>*\-+`_]+")
_MARKDOWN_SUFFIX = re.compile(r"[\s*`_]+$")


def _stance_core(line: str) -> str:
    """A candidate line without its decoration: surrounding ``*`` ``_`` `` ` ``, 【】 [] 「」,
    end punctuation, a trailing parenthetical and a leading 整體, until nothing changes."""
    core = line
    while True:
        before = core
        core = core.strip(_STANCE_EDGES).rstrip(_STANCE_END_PUNCTUATION)
        for opening, closing in _STANCE_PAIRS:
            if core.startswith(opening) and core.endswith(closing):
                core = core[len(opening) : -len(closing)]
        core = _STANCE_NOTE.sub("", core).removeprefix("整體")
        if core == before:
            return core


def _stance_of(line: str) -> AdviceStance | None:
    core = _stance_core(line)
    match = _STANCE_LINE.match(core)
    if match is None:
        return None
    if sum(1 for word in _STANCE_WORDS if word in core) != 1:
        return None  # "立場：中性偏多" names two stances: not readable
    return _STANCE_WORDS[match.group("word")]


def parse_stance_line(text: str) -> tuple[str, AdviceStance | None]:
    """Split the ``立場：…`` line off a streamed guide.

    Looks at the last ``STANCE_SCAN_LINES`` non-empty lines, the lowest match winning, and
    tolerates markdown emphasis, brackets, a leading 整體, a trailing note such as （短線）
    and a full- or half-width colon. Returns the text without that one line (everything
    else kept, a disclaimer after it included; trailing blank space removed) and the stance,
    or the text unchanged and ``None`` when there is no stance line.
    """
    lines = text.split("\n")
    seen = 0
    for index in range(len(lines) - 1, -1, -1):
        if not lines[index].strip():
            continue
        stance = _stance_of(lines[index])
        if stance is not None:
            rest = lines[:index] + lines[index + 1 :]
            # The line sat between two blank lines: keep one of them, not both.
            if 0 < index < len(rest) and not rest[index - 1].strip() and not rest[index].strip():
                del rest[index]
            return "\n".join(rest).rstrip(), stance
        seen += 1
        if seen == STANCE_SCAN_LINES:
            break
    return text, None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def payload_data_sufficient(payload: dict[str, Any]) -> bool:
    """Whether the advice rests on real market data: the same rule debates and proposals
    apply (``market_environment.latest.source`` is not the demo generator). A payload that
    carries its own ``data_sufficient`` flag keeps it."""
    flag = payload.get("data_sufficient")
    if isinstance(flag, bool):
        return flag
    latest = _mapping(_mapping(payload.get("market_environment")).get("latest"))
    return latest.get("source") != SYNTHETIC_SOURCE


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


def _finite(value: Any) -> Any:
    """``value`` with NaN and infinities replaced by ``None`` (JSONB rejects them)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return value


def _plain_json(value: Any) -> Any:
    """``value`` as plain JSON: dates, UUIDs and decimals as strings, no non-finite floats."""
    return _finite(json.loads(json.dumps(value, ensure_ascii=False, default=str)))


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def trim_evidence(payload: dict[str, Any], max_bytes: int = EVIDENCE_MAX_BYTES) -> dict[str, Any]:
    """The payload the model was shown, as plain JSON, without bulky series and within
    ``max_bytes``.

    Series (backtest equity curves, trade lists, any very long list) go first. When the
    result is still too large only the top-level key names are kept, flagged as truncated.
    The input is never modified.
    """
    trimmed = _plain_json(_drop_series(payload))
    if _json_size(trimmed) <= max_bytes:
        return trimmed
    return {"truncated": True, "keys": sorted(str(key) for key in payload)}


def headline_of(text: str) -> str:
    """The first non-empty line of ``text`` without markdown markers, cut to the limit."""
    for line in text.splitlines():
        cleaned = _MARKDOWN_SUFFIX.sub("", _MARKDOWN_PREFIX.sub("", line)).strip()
        if cleaned:
            return cleaned[:HEADLINE_LIMIT]
    return ""


class AdviceRecorder:
    """Builds and stores ``AdviceRecord`` rows; every public method is failure-safe."""

    def __init__(
        self,
        repository: AdviceRepository,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self._clock = clock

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
        """The streamed guide: the text without its stance line, the stance from that line."""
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
        created_at = self._clock()
        as_of = min(as_of, created_at.astimezone(TAIPEI).date())  # never a future data date
        signal = _mapping(payload.get("symbol_signal"))
        environment = _mapping(payload.get("market_environment"))
        fields.setdefault("data_sufficient", payload_data_sufficient(payload))
        calendar = await self._calendar()
        if not fields.get("name"):
            fields["name"] = await self._name_of(symbol, calendar + [as_of])
        evidence = trim_evidence(payload)
        record = AdviceRecord(
            id=uuid4(),
            symbol=symbol,
            as_of=as_of,
            created_at=created_at,
            headline=headline[:HEADLINE_LIMIT],
            text=text[:TEXT_LIMIT],
            signal_action=_text_or_none(signal.get("action")),
            signal_score=_number_or_none(signal.get("score")),
            regime=_text_or_none(environment.get("regime")),  # the market's, not the stock's
            backdated=len([day for day in calendar if day > as_of]) >= BACKDATED_SESSIONS,
            evidence=evidence,
            evidence_bytes=_json_size(evidence),
            **fields,
        )
        await self.repository.save_advice(record)
        return record.id

    # Each read below has its own try/except: a failure costs only that detail. On Postgres
    # the failed statement leaves the request's transaction aborted; ``save_advice`` clears
    # that before it writes.

    async def _calendar(self) -> list[date]:
        """The newest ``BACKDATED_SESSIONS`` market sessions; empty when unavailable (the
        advice is then not marked backdated)."""
        try:
            return await self.repository.list_market_trading_dates(  # type: ignore[attr-defined]
                None, as_of=None, limit=BACKDATED_SESSIONS
            )
        except Exception:
            log.warning("market calendar unavailable; advice not marked backdated", exc_info=True)
            return []

    async def _name_of(self, symbol: str, dates: list[date]) -> str:
        """The stock's name from the official daily rows (the ETF table for ETFs) on the
        given sessions; empty when unknown or the read fails."""
        wanted = symbol.strip().upper()
        repo: Any = self.repository
        try:
            if is_etf_symbol(wanted):
                rows = await repo.list_etf_rows([wanted], as_of=None, sessions=BACKDATED_SESSIONS)
            else:
                rows = await repo.list_market_stock_rows([wanted], sorted(set(dates)))
        except Exception:
            log.warning("could not look up the name of %s for its advice", symbol, exc_info=True)
            return ""
        named = [row for row in rows if row.symbol.upper() == wanted and row.name]
        return max(named, key=lambda row: row.trading_date).name if named else ""


def _text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _number_or_none(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None
