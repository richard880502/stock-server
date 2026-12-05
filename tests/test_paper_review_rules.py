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


def test_flow_reversal_needs_all_three_conditions_and_a_minimum_size():
    th = r.DEFAULT_THRESHOLDS
    volume = 100_000_000  # 0.5% of it is 500,000 shares (500 lots)
    alert = r.flow_alert(5_000_000, -2_000_000, -8_000_000, volume, th)
    assert alert.severity == "watch" and "買超 5,000 張" in alert.message
    assert "賣超 2,000 張" in alert.message and "賣超 8,000 張" in alert.message
    assert r.flow_alert(0, -1_000_000, -1_000_000, volume) is None  # no buying before the buy
    assert r.flow_alert(1_000_000, 0, -1_000_000, volume) is None  # last 5 not net selling
    assert r.flow_alert(1_000_000, -1_000_000, 0, volume) is None  # last 20 not net selling
    assert r.flow_alert(None, -1_000_000, -1_000_000, volume) is None
    assert r.flow_alert(1_000_000, None, -1_000_000, volume) is None
    assert r.flow_alert(1_000_000, -1_000_000, None, volume) is None
    assert r.flow_alert(1_000_000, -1_000_000, -1_000_000, None) is None
    assert r.flow_alert(1_000_000, -1_000_000, -1_000_000, 0) is None


def test_flow_minimum_size_boundary_on_each_of_the_three_nets():
    volume = 100_000_000
    floor = 500_000  # flow_min_volume_pct 0.5
    assert r.flow_alert(floor, -floor, -floor, volume) is not None  # exactly the floor counts
    assert r.flow_alert(floor - 1, -floor, -floor, volume) is None
    assert r.flow_alert(floor, -floor + 1, -floor, volume) is None
    assert r.flow_alert(floor, -floor, -floor + 1, volume) is None
    assert r.flow_alert(50, -50, -50, volume) is None  # a few shares never trigger


def test_flow_amounts_never_read_zero_lots():
    th = r.Thresholds(flow_min_volume_pct=0)
    alert = r.flow_alert(5_000, -400, -900, 1_000_000, th)
    assert "賣超 400 股" in alert.message and "賣超 900 股" in alert.message
    assert "0 張" not in alert.message and "買超 5 張" in alert.message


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
    assert "2 個交易日後" in near.message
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


def test_ex_date_today_is_worded_as_today():
    today = r.ex_date_alert(
        kind="ex_dividend",
        ex_date=date(2026, 12, 10),
        sessions_away=0,
        shares=1_000,
        cash_per_share=7,
        stock_per_share=None,
    )
    assert today.severity == "watch" and today.message.startswith("今天除息")
    assert "個交易日後" not in today.message


def test_wording_describes_and_never_instructs():
    messages = [
        r.stop_alert(D("90"), D("95")).message,
        r.stop_alert(D("96"), D("95")).message,
        r.target_alert(D("120"), D("110")).message,
        r.target_alert(D("109"), D("110")).message,
        r.signal_alert("avoid", 20, "hold", 60).message,
        r.signal_alert("reduce", 40, None, None).message,
        r.flow_alert(1_000_000, -1_000_000, -1_000_000, 10_000_000).message,
        r.risk_flag_alert("disposition", None, None).message,
        r.risk_flag_alert("attention", None, None).message,
        r.concentration_alert(60).message,
        r.no_stop_alert().message,
    ]
    for text in messages:
        for phrase in ("請", "可以考慮", "建議", "應該", "了結", "出場", "留意"):
            assert phrase not in text, (phrase, text)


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
