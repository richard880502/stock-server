"""The panel codec: what it keeps, what it drops and what it raises."""

from __future__ import annotations

import json
import types
import zlib
from datetime import date

import numpy as np
import pytest

from quant_signal.quant.strategy_panel import (
    PANEL_FORMAT,
    PanelRow,
    decode_day,
    encode_day,
)


def row(symbol: str = "2330", **overrides: object) -> types.SimpleNamespace:
    """A source row shaped like a SnapshotRow."""
    values: dict[str, object] = {
        "symbol": symbol,
        "name": "台積電",
        "market": "TW",
        "close": 950.0,
        "metrics": {"pe": 18.5, "roe": 0.31},
        "flags": ["trend_up"],
        "scores": {"value": 1.2},
        "composite": 0.88,
        "flow_through": None,
    }
    values.update(overrides)
    return types.SimpleNamespace(**values)


def snapshot_value(row: PanelRow, key: str) -> object:
    """The lookup the screener does on a stored row (local copy of the real one)."""
    if key == "composite":
        return row.composite
    if key in row.scores:
        return row.scores.get(key)
    return row.metrics.get(key)


def test_round_trip_keeps_every_field() -> None:
    data = encode_day([row()])
    document = json.loads(zlib.decompress(data).decode("utf-8"))
    assert document["format"] == PANEL_FORMAT
    assert document["rows"] == [
        [
            "2330",
            "台積電",
            "TW",
            950.0,
            {"pe": 18.5, "roe": 0.31},
            ["trend_up"],
            {"value": 1.2},
            0.88,
        ]
    ]
    assert decode_day(data) == [
        PanelRow(
            symbol="2330",
            name="台積電",
            market="TW",
            close=950.0,
            metrics={"pe": 18.5, "roe": 0.31},
            flags=("trend_up",),
            scores={"value": 1.2},
            composite=0.88,
        )
    ]


def test_metrics_drop_unusable_values() -> None:
    source = row(
        metrics={
            "pe": float("nan"),
            "roe": float("inf"),
            "turnover": None,
            "industry": "semiconductor",
            "day": date(2024, 1, 2),
            "pe_ok": 10.0,
        }
    )
    decoded = decode_day(encode_day([source]))[0]
    assert decoded.metrics == {"pe_ok": 10.0}


def test_metrics_keep_booleans_as_booleans() -> None:
    source = row(metrics={"breakout": True, "gap": False})
    decoded = decode_day(encode_day([source]))[0]
    assert decoded.metrics["breakout"] is True
    assert decoded.metrics["gap"] is False
    assert b'"breakout":true' in zlib.decompress(encode_day([source]))


def test_metrics_keep_ints_as_ints() -> None:
    source = row(metrics={"days": 42, "pe": 12.0})
    decoded = decode_day(encode_day([source]))[0]
    assert decoded.metrics["days"] == 42
    assert isinstance(decoded.metrics["days"], int)
    assert not isinstance(decoded.metrics["days"], bool)
    assert decoded.metrics["pe"] == 12.0
    assert b'"days":42' in zlib.decompress(encode_day([source]))


def test_values_round_to_six_significant_digits() -> None:
    source = row(
        metrics={"pe": 1234.56789, "ratio": 0.000123456789},
        scores={"value": 1.234567891},
        composite=0.8812345678,
    )
    decoded = decode_day(encode_day([source]))[0]
    assert decoded.metrics["pe"] == pytest.approx(1234.57)
    assert decoded.metrics["ratio"] == pytest.approx(0.000123457)
    assert decoded.scores["value"] == pytest.approx(1.23457)
    assert decoded.composite == pytest.approx(0.881235)


def test_missing_composite_and_scores_are_absent() -> None:
    decoded = decode_day(encode_day([row(composite=None, scores={"value": None})]))[0]
    assert decoded.composite is None
    assert decoded.scores == {}
    assert decode_day(encode_day([row(composite=float("inf"))]))[0].composite is None


def test_rows_are_sorted_and_bytes_are_deterministic() -> None:
    first = [row("2330"), row("1101"), row("2454")]
    second = [row("2454"), row("2330"), row("1101")]
    data = encode_day(first)
    assert encode_day(second) == data
    assert [item.symbol for item in decode_day(data)] == ["1101", "2330", "2454"]


def test_numpy_scalars_are_converted() -> None:
    source = row(
        metrics={"pe": np.float64(12.3456789), "flag": np.bool_(True), "days": np.int32(7)},
        scores={"value": np.float32(1.5)},
        composite=np.float64(0.5),
    )
    decoded = decode_day(encode_day([source]))[0]
    assert decoded.metrics["pe"] == pytest.approx(12.3457)
    assert decoded.metrics["flag"] is True
    assert decoded.metrics["days"] == 7
    assert isinstance(decoded.metrics["days"], int)
    assert decoded.scores["value"] == 1.5
    assert decoded.composite == 0.5


def test_non_finite_close_becomes_zero() -> None:
    rows = [row("2330", close=float("nan")), row("1101", close=None)]
    decoded = {item.symbol: item for item in decode_day(encode_day(rows))}
    assert decoded["2330"].close == 0.0
    assert decoded["1101"].close == 0.0


def test_wrong_format_number_raises() -> None:
    document = {"format": PANEL_FORMAT + 1, "rows": []}
    data = zlib.compress(json.dumps(document).encode("utf-8"), 6)
    with pytest.raises(ValueError, match="unsupported panel format"):
        decode_day(data)


def test_garbage_bytes_raise() -> None:
    with pytest.raises(ValueError, match="corrupt panel data"):
        decode_day(b"this is not a panel")
    with pytest.raises(ValueError, match="corrupt panel data"):
        decode_day(zlib.compress(b'{"format": 1, "rows": [1, 2]}', 6))


def test_empty_day_round_trips() -> None:
    assert decode_day(encode_day([])) == []


def test_decoded_row_works_with_snapshot_value() -> None:
    source = row(metrics={"pe": 18.5, "breakout": True}, scores={"value": 1.2})
    decoded = decode_day(encode_day([source]))[0]
    assert snapshot_value(decoded, "composite") == 0.88
    assert snapshot_value(decoded, "value") == 1.2
    assert snapshot_value(decoded, "pe") == 18.5
    assert snapshot_value(decoded, "breakout") is True
    assert snapshot_value(decoded, "missing") is None
    assert "trend_up" in decoded.flags
