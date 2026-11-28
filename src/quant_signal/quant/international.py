"""Pure derivations on the international linkage series (no I/O)."""

from __future__ import annotations

from decimal import Decimal

SHARES_PER_ADR = 5  # 1 TSM ADR = 5 TSMC common shares


def change_and_pct(latest: Decimal, base: Decimal | None) -> tuple[float | None, float | None]:
    """``(latest - base, % of base)``; ``(None, None)`` without a usable base."""
    if base is None or base <= 0:
        return None, None
    change = latest - base
    return float(change), float(change / base * 100)


def adr_premium_pct(
    adr_usd: Decimal,
    usdtwd: Decimal,
    close_2330: Decimal,
    shares_per_adr: int = SHARES_PER_ADR,
) -> float | None:
    """Implied premium (+) or discount (-) of the TSM ADR to the 2330 close, in percent.

    ``(adr_usd * usdtwd / shares_per_adr) / close_2330 - 1``: the ADR price in NT$ per
    common share against Taiwan's last close. Hand-computed example: an ADR at US$200.00,
    USD/TWD 32.50 and a 2330 close of NT$1,200 -> 200 x 32.5 / 5 = NT$1,300 per share,
    1,300 / 1,200 - 1 = +8.3333 %.
    """
    if adr_usd <= 0 or usdtwd <= 0 or close_2330 <= 0 or shares_per_adr <= 0:
        return None
    return float((adr_usd * usdtwd / shares_per_adr / close_2330 - 1) * 100)
