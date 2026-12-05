"""Pure rules of the daily holdings review: every alert kind and its boundaries."""

from datetime import date
from decimal import Decimal

from quant_signal.quant import paper_review as r

D = Decimal


def test_stop_crossed_and_boundary():
    assert r.stop_alert(D("95"), D("95")).severity == "action"  # equal counts as crossed
    assert r.stop_alert(D("94.9"), D("95")).severity == "action"
    alert = r.stop_alert(D("100"), D("97"))  # gap 3.0% of the close: inside the band
    assert alert.severity == "watch" and alert.kind == "stop_loss"
    assert r.stop_alert(D("100"), D("96.99")) is None  # 3.01%: outside
    assert r.stop_alert(D("120"), D("95")) is None


def test_target_reached_and_boundary():
    assert r.target_alert(D("110"), D("110")).severity == "action"
    assert r.target_alert(D("111"), D("110")).severity == "action"
    assert r.target_alert(D("100"), D("103")).severity == "watch"  # exactly 3%
    assert r.target_alert(D("100"), D("103.01")) is None
    assert r.target_alert(D("80"), D("110")) is None


def test_custom_band():
    th = r.Thresholds(near_band_pct=1.0)
    assert r.stop_alert(D("100"), D("98"), th) is None
    assert r.stop_alert(D("100"), D("99"), th).severity == "watch"


def test_distance_signs():
    assert r.distance_pct(D("100"), D("95")) == -5.0
    assert r.distance_pct(D("100"), D("110")) == 10.0


def test_no_stop_is_info():
    alert = r.no_stop_alert()
    assert (alert.kind, alert.severity) == ("no_stop", "info")
    assert alert.message == "這筆持股沒有設定停損價。"


def test_signal_turn():
    assert r.signal_alert("hold", 55, "hold", 58) is None
    assert r.signal_alert("increase", 75, "hold", 55) is None  # rose
    assert r.signal_alert("hold", 55, None, None) is None
    drop = r.signal_alert("hold", 55, "increase", 72)  # fell one category, still not bearish
    assert drop.severity == "watch" and "偏多配置" in drop.message and "維持觀察" in drop.message
    assert r.signal_alert("reduce", 40, "hold", 55).severity == "watch"
    assert r.signal_alert("reduce", 40, "reduce", 42).severity == "watch"  # bearish, no drop
    assert r.signal_alert("avoid", 20, "avoid", 25).severity == "action"
    assert r.signal_alert("reduce", 40, "increase", 75).severity == "action"  # fell two
    assert r.signal_alert("bogus", 1, "hold", 50) is None


def test_flow_reversal_needs_all_three_conditions():
    th = r.DEFAULT_THRESHOLDS
    alert = r.flow_alert(5_000_000, -2_000_000, -8_000_000, th)
    assert alert.severity == "watch" and "5,000 張" in alert.message
    assert "2,000 張" in alert.message and "8,000 張" in alert.message
    assert r.flow_alert(0, -1, -1) is None  # not buying at the open (strictly above zero)
    assert r.flow_alert(1, 0, -1) is None  # last 5 not net selling
    assert r.flow_alert(1, -1, 0) is None  # last 20 not net selling
    assert r.flow_alert(None, -1, -1) is None
    assert r.flow_alert(1, None, -1) is None
    assert r.flow_alert(1, -1, None) is None


def test_ex_date_severity_by_distance_and_amounts():
    near = r.ex_date_alert(
        kind="ex_dividend",
        ex_date=date(2026, 12, 10),
        sessions_away=2,
        shares=2_000,
        cash_per_share=1.5,
        stock_per_share=None,
    )
    assert near.severity == "watch" and "NT$3,000" in near.message and "除息" in near.message
    far = r.ex_date_alert(
        kind="ex_rights_dividend",
        ex_date=date(2026, 12, 14),
        sessions_away=3,
        shares=1_500,
        cash_per_share=None,
        stock_per_share=0.05,
    )
    assert far.severity == "info" and "約配 75 股" in far.message and "除權息" in far.message
    unknown = r.ex_date_alert(
        kind="ex_dividend",
        ex_date=date(2026, 12, 14),
        sessions_away=5,
        shares=1000,
        cash_per_share=None,
        stock_per_share=None,
    )
    assert "尚未公布" in unknown.message


def test_risk_flags():
    disposition = r.risk_flag_alert("disposition", date(2026, 12, 20), "連續漲幅過大")
    assert disposition.severity == "action" and "2026-12-20" in disposition.message
    attention = r.risk_flag_alert("attention", None, None)
    assert attention.severity == "watch" and attention.kind == "risk_flag"


def test_concentration_boundaries():
    assert r.concentration_alert(29.99) is None
    assert r.concentration_alert(30.0).severity == "watch"
    assert r.concentration_alert(49.99).severity == "watch"
    assert r.concentration_alert(50.0).severity == "action"
    assert "50%" in r.concentration_alert(80).message


def test_sorting_and_worst():
    a = r.Alert("x", "info", "i")
    b = r.Alert("y", "action", "a")
    c = r.Alert("z", "watch", "w")
    assert [x.severity for x in r.sort_alerts([a, b, c])] == ["action", "watch", "info"]
    assert r.worst_severity([a, c]) == "watch"
    assert r.worst_severity([]) is None
