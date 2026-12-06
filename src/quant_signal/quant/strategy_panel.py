"""Compact storage of one date's whole-market screener snapshot.

The panel is a pure codec built on the standard library only: it packs the ``SnapshotRow``
objects a screener run produces into one zlib-compressed JSON document per date and reads
them back as light ``PanelRow`` objects. A decoded row exposes ``symbol``, ``flags``,
``composite``, ``scores`` and ``metrics``, which is all the screener's row helpers read.
"""

from __future__ import annotations

import json
import math
import zlib
from collections.abc import Iterable
from dataclasses import dataclass

__all__ = ["PANEL_FORMAT", "PanelRow", "decode_day", "encode_day"]

PANEL_FORMAT = 1
"""The only document number this module writes and reads."""

_DIGITS = 6  # significant digits kept for every stored float


@dataclass(frozen=True)
class PanelRow:
    """One stock on one date as the panel stores it (light, ready for the row helpers)."""

    symbol: str
    name: str
    market: str
    close: float
    metrics: dict[str, object]  # only finite numbers and booleans; missing values are absent
    flags: tuple[str, ...]
    scores: dict[str, float]  # missing scores are absent
    composite: float | None


# ------------------------------------------------------------------ value cleaning


def _plain(value: object) -> object:
    """Unwrap numpy scalars and other one-value wrappers without importing them."""
    item = getattr(value, "item", None)
    if callable(item):
        return item()
    return value


def _number(value: object) -> float | int | None:
    """A finite number rounded to six significant digits, else None (bools are not numbers)."""
    plain = _plain(value)
    if isinstance(plain, bool):
        return None
    if isinstance(plain, int):
        return plain
    if not isinstance(plain, float) or not math.isfinite(plain):
        return None
    return float(f"{plain:.{_DIGITS}g}")


def _metrics(raw: object) -> dict[str, object]:
    """Keep booleans as booleans and finite numbers only; drop everything else."""
    kept: dict[str, object] = {}
    if not isinstance(raw, dict):
        return kept
    for key, value in raw.items():
        plain = _plain(value)
        if isinstance(plain, bool):
            kept[str(key)] = plain
            continue
        number = _number(plain)
        if number is not None:
            kept[str(key)] = number
    return kept


def _scores(raw: object) -> dict[str, float]:
    """Finite scores only, rounded like the metrics."""
    kept: dict[str, float] = {}
    if not isinstance(raw, dict):
        return kept
    for key, value in raw.items():
        number = _number(value)
        if number is not None:
            kept[str(key)] = float(number)
    return kept


def _close(value: object) -> float:
    """The close as a finite float; a missing or unusable one becomes 0.0."""
    number = _number(value)
    return 0.0 if number is None else float(number)


def _composite(value: object) -> float | None:
    """The composite score, or None when it is missing or not finite."""
    number = _number(value)
    return None if number is None else float(number)


def _flags(raw: object) -> list[str]:
    """The flags in the row's own order."""
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item) for item in raw]


# ---------------------------------------------------------------------- codec


def encode_day(rows: Iterable[object]) -> bytes:
    """zlib-compressed UTF-8 JSON of one date's rows (objects with the SnapshotRow attributes).

    Rows are written in ascending symbol order whatever the input order, so the same rows
    always give the same bytes.
    """
    document = {
        "format": PANEL_FORMAT,
        "rows": [_encode_row(row) for row in sorted(rows, key=lambda row: row.symbol)],
    }
    text = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return zlib.compress(text.encode("utf-8"), 6)


def decode_day(data: bytes) -> list[PanelRow]:
    """The inverse of :func:`encode_day`, in the stored order."""
    try:
        document = json.loads(zlib.decompress(data).decode("utf-8"))
    except Exception as exc:  # zlib.error, UnicodeDecodeError, json.JSONDecodeError
        raise ValueError("corrupt panel data") from exc
    if not isinstance(document, dict):
        raise ValueError("corrupt panel data")
    if document.get("format") != PANEL_FORMAT:
        raise ValueError("unsupported panel format")
    rows = document.get("rows")
    if not isinstance(rows, list):
        raise ValueError("corrupt panel data")
    return [_decode_row(item) for item in rows]


def _encode_row(row: object) -> list[object]:
    """One row as a compact list (a list, not a dict, to save space)."""
    return [
        str(row.symbol),
        str(row.name),
        str(row.market),
        _close(row.close),
        _metrics(row.metrics),
        _flags(row.flags),
        _scores(row.scores),
        _composite(row.composite),
    ]


def _decode_row(item: object) -> PanelRow:
    """One stored list back into a light row object.

    The values are taken as stored: ``encode_day`` already kept only booleans and finite
    numbers (JSON cannot hold anything else here), and cleaning two hundred thousand of them
    again on every read was most of the time a backtest spent decoding.
    """
    if not isinstance(item, list) or len(item) != 8:
        raise ValueError("corrupt panel data")
    symbol, name, market, close, metrics, flags, scores, composite = item
    if not isinstance(metrics, dict) or not isinstance(scores, dict):
        raise ValueError("corrupt panel data")
    return PanelRow(
        symbol=str(symbol),
        name=str(name),
        market=str(market),
        close=float(close),
        metrics=metrics,
        flags=tuple(str(flag) for flag in flags) if isinstance(flags, list) else (),
        scores=scores,
        composite=None if composite is None else float(composite),
    )
