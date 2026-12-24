"""Program checks of what the debate models wrote (playbook spec 9). Pure: no I/O, no model.

A model may only write ``{{fact_id}}`` where a number belongs; the program puts the fact's own
text there. Every sentence is scanned for numbers written by hand, unknown fact ids and banned
words, quoted comparisons are evaluated on the fact values, and the evidence grade of what a
claim rests on limits how far a judge may rate it.

Each problem is a short machine reason, so it can be sent back in the one retry of a step.

What this cannot catch: correct numbers with a far-fetched explanation.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from quant_signal.domain.playbook import (
    CheckResult,
    ClaimDraft,
    ComparisonDraft,
    ConcessionDraft,
    DebateClaim,
    DebateConcession,
    DebaterOutput,
    Fact,
    JudgeOutput,
    RulingVerdict,
    TextPart,
    WatchItem,
)

Facts = Mapping[str, Fact]

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.]+)\s*\}\}")

_NUMERALS = "零〇一二三四五六七八九十百千萬万億亿兆兩两倆壹貳贰叁肆陸柒捌玖拾佰仟廿卅"
_MAGNITUDES = "十百千萬万億亿兆拾佰仟廿卅"
_UNITS = (
    "個百分點|個標準差|個交易日|個禮拜|個星期|個半月|個月|交易日|百分點|"
    "成|倍|元|塊|天|日|點|檔|趴|週|周|月|年|季|名|筆|次|張|股|億|萬|折|半"
)
# Checked before the idioms, which would otherwise hide "百分之一".
_PERCENT_WORDS = re.compile("百分|分之|翻倍")
# Fixed words and idioms in which a numeral is not a quantity.
_IDIOMS = re.compile(
    "|".join(
        (
            "三大法人|八大公股|八大行庫|三大|半年線",
            "千萬(?=不|別|要|勿)|萬一|一般|一旦|一定|唯一|統一|一樣|一起|一直|一些|一律|一致",
            "一併|一再|一味|一向|一邊|單一|同一|之一|一旁|一概|一時|一陣|一如|一切|進一步",
            "一步|一口氣|一方|一成不變|一次性|一年內?高點|一點點",
            "(?<=[有高低多少好快慢大小強弱遠早晚了])一點",
            "十分(?!之)",
            "第一(?![名天日週周月季年次檔])",
            "(?:這|那|另|某|每|任何)一(?:個|天|日|週|周|月|季|年|次|檔|點|項|筆|段|波|邊)?",
            "(?:前|上|下|後|隔)一個?(?:交易日|天|日|週|周|月|季|次)",
            "(?:這|那)[兩三](?:點|項|者)",
            "再一次|又一次|兩者|兩邊|兩面|兩難",
        )
    )
)
_QUANTITY = re.compile(
    f"[{_NUMERALS}]+(?:多|餘|來|幾)?(?:{_UNITS})"
    f"|(?=[{_NUMERALS}]*[{_MAGNITUDES}])[{_NUMERALS}]{{2,}}"
)
_BANNED = re.compile(
    "保證(?!金)|必漲|必跌|必賺|必賠|穩賺|穩賠|穩贏|穩漲|包贏|目標價|目標股價|"
    "一定會?[漲跌]|肯定會?[漲跌]|停損價|停損點|停利價|零風險|無風險|保本|"
    "建議(?:買|賣|加碼|下單|進場|出場)|應該(?:買|賣|下單|加碼)|你應該|趕快買|快進場|快下單"
)
_SENTENCE = re.compile(r"[^。！？；!?;\n]*[。！？；!?;\n]|[^。！？；!?;\n]+$")

_VERDICT_ORDER: dict[str, int] = {"rejected": 0, "weak": 1, "stands": 2}
CEILING_REASONS: dict[str, str] = {
    "rejected": "只引用回測顯示沒有用的數據，程式判定不採用。",
    "weak": "只引用新聞或未經測試的數據，程式判定最高只能算薄弱。",
}


def has_banned_word(text: str) -> bool:
    return _BANNED.search(_squeeze(text)) is not None


def _squeeze(text: str) -> str:
    """Without spaces and invisible characters, which could split a number or a word."""
    return "".join(c for c in text if not c.isspace() and unicodedata.category(c) != "Cf")


def placeholder_ids(text: str) -> list[str]:
    return _unique(_PLACEHOLDER.findall(text))


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def substitute(text: str, facts: Facts) -> list[TextPart]:
    """``text`` with each placeholder replaced by the fact's text. Ids must be known."""
    parts: list[TextPart] = []
    for index, piece in enumerate(_PLACEHOLDER.split(text)):
        if index % 2:
            parts.append(TextPart(text=facts[piece].text, fact_id=piece))
        elif piece:
            parts.append(TextPart(text=piece))
    return parts


def scan_text(text: str, facts: Facts, *, allowed: Collection[str] = ()) -> list[str]:
    """Why a sentence of a model may not be shown; empty when it may.

    ``allowed``: claim ids the sentence may name (a judge refers to "S1")."""
    reasons = [
        f"unknown fact id '{fact_id}'" for fact_id in placeholder_ids(text) if fact_id not in facts
    ]
    rest = _PLACEHOLDER.sub("□", text)
    if "{" in rest or "}" in rest:
        reasons.append("malformed placeholder — write exactly {{fact_id}}")
    for name in sorted(allowed, key=len, reverse=True):
        rest = re.sub(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", "□", rest)
    rest = _squeeze(rest)
    digits = re.search(r"[^□]{0,4}?((?:[0-9０-９][0-9０-９.,．，]*)+)", rest)
    other = next((c for c in rest if unicodedata.category(c).startswith("N")), None)
    if digits or other:
        found = digits.group(1) if digits else other
        reasons.append(f"raw number '{found}' — use a {{{{fact_id}}}} placeholder")
    percent = re.search("[%％‰﹪٪]", rest) or _PERCENT_WORDS.search(rest)
    if percent:
        reasons.append(f"raw percentage '{percent.group()}' — use a {{{{fact_id}}}} placeholder")
    quantity = _QUANTITY.search(_IDIOMS.sub("□", rest))
    if quantity:
        found = quantity.group()
        reasons.append(f"written-out number '{found}' — use a {{{{fact_id}}}} placeholder")
    banned = _BANNED.search(_squeeze(text))
    if banned:
        reasons.append(f"banned wording '{banned.group()}'")
    return reasons


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def evaluate_check(check: ComparisonDraft, facts: Facts) -> CheckResult | str:
    """The comparison worked out by the program, or the reason it cannot be."""
    ids = [check.left] if check.right is None else [check.left, check.right]
    unknown = [fact_id for fact_id in ids if fact_id not in facts]
    if unknown:
        return f"unknown fact id '{unknown[0]}' in checks"
    left = facts[check.left]
    if check.op in ("gt", "lt"):
        right = facts[check.right or ""]
        if not (_is_number(left.value) and _is_number(right.value)) or left.unit != right.unit:
            return (
                f"check '{check.left} {check.op} {check.right}' needs two numeric facts "
                "with the same unit"
            )
        holds = left.value > right.value if check.op == "gt" else left.value < right.value
        word = "高於" if check.op == "gt" else "低於"
        sentence = f"{left.label} {left.text} {word} {right.label} {right.text}"
    elif check.op in ("positive", "negative"):
        if not _is_number(left.value):
            return f"check '{check.op}' needs a numeric fact, not '{check.left}'"
        holds = left.value > 0 if check.op == "positive" else left.value < 0
        word = "為正" if check.op == "positive" else "為負"
        sentence = f"{left.label} {left.text} {word}"
    else:
        if not isinstance(left.value, bool):
            return f"check '{check.op}' needs a yes/no fact, not '{check.left}'"
        holds = left.value is (check.op == "is_true")
        word = "是" if check.op == "is_true" else "否"
        sentence = f"{left.label}為「{word}」"
    return CheckResult(
        left=check.left,
        op=check.op,
        right=check.right,
        holds=holds,
        text=f"{sentence}：{'成立' if holds else '不成立'}",
    )


def ceiling(fact_ids: Collection[str], facts: Facts) -> RulingVerdict:
    """The best verdict a claim resting on these facts may get."""
    grades = {
        "news" if fact_id.startswith("news.") else facts[fact_id].grade for fact_id in fact_ids
    }
    if grades == {"tested_useless"}:
        return "rejected"
    if grades <= {"tested_useless", "news", "untested"}:
        return "weak"
    return "stands"


def cap(verdict: RulingVerdict, limit: RulingVerdict) -> RulingVerdict:
    return verdict if _VERDICT_ORDER[verdict] <= _VERDICT_ORDER[limit] else limit


@dataclass
class CheckedClaim:
    draft: ClaimDraft
    claim: DebateClaim  # carries the model's id
    ceiling: RulingVerdict


@dataclass
class CheckedSide:
    claims: list[CheckedClaim] = field(default_factory=list)  # accepted and returned
    concede: DebateConcession | None = None
    concede_draft: ConcessionDraft | None = None
    strongest: str | None = None  # the model's id of an accepted claim
    dropped: int = 0
    reasons: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> list[CheckedClaim]:
        return [item for item in self.claims if item.claim.status == "accepted"]


def check_claim(draft: ClaimDraft, facts: Facts) -> tuple[CheckedClaim | None, list[str]]:
    reasons = scan_text(draft.text, facts)
    reasons += [f"unknown fact id '{f}' in facts" for f in draft.facts if f not in facts]
    results: list[CheckResult] = []
    for check in draft.checks:
        found = evaluate_check(check, facts)
        if isinstance(found, str):
            reasons.append(found)
        else:
            results.append(found)
    quoted = _unique(
        placeholder_ids(draft.text)
        + [f for result in results for f in (result.left, result.right) if f]
    )
    used = _unique(quoted + draft.facts)
    if not used:
        reasons.append("claim cites no fact — use a {{fact_id}} placeholder")
    if reasons:
        return None, _unique(reasons)
    claim = DebateClaim(
        id=draft.id,
        parts=substitute(draft.text, facts),
        checks=results,
        fact_ids=used,
        status="accepted" if all(result.holds for result in results) else "returned",
    )
    # What the sentence itself quotes decides the grade; a padded "facts" list does not.
    return CheckedClaim(draft, claim, ceiling(quoted or used, facts)), []


def check_side(output: DebaterOutput, facts: Facts) -> CheckedSide:
    side = CheckedSide()
    seen: set[str] = set()
    for draft in output.claims:
        if draft.id in seen:
            side.dropped += 1
            side.reasons.append(f"claim {draft.id}: duplicate id")
            continue
        seen.add(draft.id)
        checked, reasons = check_claim(draft, facts)
        side.reasons += [f"claim {draft.id}: {reason}" for reason in reasons]
        if checked is None:
            side.dropped += 1
        else:
            side.claims.append(checked)

    concede = output.concede
    reasons = scan_text(concede.text, facts)
    if concede.fact not in facts:
        reasons.append(f"unknown fact id '{concede.fact}'")
    if reasons:
        side.reasons += [f"concede: {reason}" for reason in _unique(reasons)]
    else:
        side.concede = DebateConcession(
            fact_id=concede.fact, parts=substitute(concede.text, facts)
        )
        side.concede_draft = concede

    if output.strongest not in seen:
        side.reasons.append(f"strongest: unknown claim id '{output.strongest}'")
    elif any(item.draft.id == output.strongest for item in side.accepted):
        side.strongest = output.strongest
    return side


@dataclass
class CheckedRuling:
    verdict: RulingVerdict
    reason: list[TextPart]


@dataclass
class CheckedJudge:
    view: str
    rulings: dict[str, CheckedRuling] = field(default_factory=dict)
    summary: list[TextPart] = field(default_factory=list)  # empty: no sentence passed
    watch_items: list[WatchItem] = field(default_factory=list)
    strongest_bull: str | None = None
    strongest_bear: str | None = None
    reasons: list[str] = field(default_factory=list)


def _sentences(text: str, facts: Facts, claim_ids: Collection[str], where: str, out: list[str]):
    """``text`` without the sentences that fail; their reasons go to ``out``."""
    kept = []
    for sentence in _SENTENCE.findall(text):
        reasons = scan_text(sentence, facts, allowed=claim_ids)
        if reasons:
            out += [f"{where}: {reason}" for reason in reasons]
        else:
            kept.append(sentence)
    return "".join(kept).strip()


def check_judge(
    output: JudgeOutput, facts: Facts, *, bull: Collection[str], bear: Collection[str]
) -> CheckedJudge:
    """``bull`` and ``bear``: the ids of the claims the judge was shown."""
    ids = [*bull, *bear]
    result = CheckedJudge(view=output.view)
    for ruling in output.rulings:
        if ruling.claim not in ids or ruling.claim in result.rulings:
            result.reasons.append(f"rulings: unknown or repeated claim id '{ruling.claim}'")
            continue
        reason = _sentences(ruling.reason, facts, ids, f"ruling {ruling.claim}", result.reasons)
        result.rulings[ruling.claim] = CheckedRuling(ruling.verdict, substitute(reason, facts))
    result.reasons += [
        f"rulings: claim {claim_id} has no ruling"
        for claim_id in ids
        if claim_id not in result.rulings
    ]
    summary = _sentences(output.summary, facts, ids, "summary", result.reasons)
    result.summary = substitute(summary, facts)
    for item in output.watch_items:
        reasons = scan_text(item.text, facts, allowed=ids)
        reasons += [f"unknown fact id '{f}'" for f in item.facts if f not in facts]
        if reasons:
            result.reasons += [f"watch item: {reason}" for reason in _unique(reasons)]
            continue
        result.watch_items.append(
            WatchItem(
                parts=substitute(item.text, facts),
                fact_ids=_unique(placeholder_ids(item.text) + item.facts),
            )
        )
    for name, side in (("strongest_bull", bull), ("strongest_bear", bear)):
        claim_id = getattr(output, name)
        if claim_id is None:
            continue
        if claim_id in side:
            setattr(result, name, claim_id)
        else:
            result.reasons.append(f"{name}: unknown claim id '{claim_id}'")
    return result
