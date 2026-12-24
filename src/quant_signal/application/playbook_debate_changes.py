"""What changed since a stored debate, in sentences written by the program (no model).

Compares the stored outcome with the verdict of today: the rule status, the market state, the
ranks the debate quoted and the close. Pure: no I/O. It reads the stored JSON itself, because an
older row lacks what later versions store (``rule``), and then says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from quant_signal.application.playbook_evidence import price_text
from quant_signal.domain.playbook import Fact, PlaybookVerdict, Rulebook

# The words of ``PLAYBOOK_STATUS_LABEL`` in the frontend.
STATUS_WORDS = {
    "enter": "可進場",
    "wait": "等待",
    "avoid": "避開",
    "not_listed": "不在名單",
    "insufficient": "資料不足",
}
MARKET_WORDS = ("空手", "可進場")  # the texts of the ``market.state`` fact

FORMAT_UPDATED = "辯論的格式已更新，重新辯論會用新版。"
RULE_NOT_STORED = "那天的規則結論沒有存下來，無法比較結論有沒有變。"
ONLY_DETAILS = "有些資料更新了，規則結論沒有變。"


def debate_changes(
    payload: Mapping[str, Any], verdict: PlaybookVerdict, rulebook: Rulebook
) -> list[str]:
    """Never empty: the most telling change first."""
    rule = payload.get("rule") or {}
    before = {fact["id"]: fact for fact in payload.get("facts") or []}
    now = {fact.id: fact for fact in verdict.facts}
    out = []
    if (status := rule.get("status")) is None:
        out.append(RULE_NOT_STORED)
    elif status != verdict.status:
        out.append(
            f"規則結論：{STATUS_WORDS.get(status, status)} → {STATUS_WORDS[verdict.status]}"
        )
    out += _market(before, rule, now)
    out += _ranks(before, now, rulebook)
    out += _close(before, rule, now)
    return out or [ONLY_DETAILS]


def _market(before: Mapping[str, Any], rule: Mapping[str, Any], now: Mapping[str, Fact]):
    old = before.get("market.state", {}).get("text") or rule.get("market_state")
    new = now.get("market.state")
    if old in MARKET_WORDS and new is not None and new.text != old:
        yield f"大盤規則：{old} → {new.text}"


def _ranks(before: Mapping[str, Any], now: Mapping[str, Fact], rulebook: Rulebook) -> list[str]:
    """Crossed thresholds first."""
    crossed, moved = [], []
    for setup in rulebook.setups:
        for prefix, limit, name in (
            ("stock.rank", setup.top_n, "名單範圍"),
            ("stock.rank_now", setup.keep_top, "續抱範圍"),
        ):
            old, new = before.get(f"{prefix}.{setup.key}"), now.get(f"{prefix}.{setup.key}")
            if old is None or (new is not None and new.value == old["value"]):
                continue
            line = f"{old['label']}：{old['text']} → {new.text if new else '沒有名次'}"
            was_in, is_in = old["value"] <= limit, new is not None and new.value <= limit
            if was_in == is_in:
                moved.append(line)
            else:
                verb = "進入" if is_in else "掉出"
                crossed.append(f"{line}，{verb}{name}（前 {limit} 名）")
    return crossed + moved


def _close(before: Mapping[str, Any], rule: Mapping[str, Any], now: Mapping[str, Fact]):
    old = rule.get("close") or before.get("price.close", {}).get("value")
    new = now.get("price.close")
    if old and new is not None and price_text(old) != price_text(new.value):
        yield f"收盤：{price_text(old)} → {price_text(new.value)}"
