"""The crosscheck tool: every kind of difference on made-up trades, the export over the
in-memory store, and the example rulebook of docs/playbook.md."""

from __future__ import annotations

import csv
import importlib.util
import json
import re
import shutil
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from strategy_lab_support import DAYS
from test_playbook_stats import repo, rulebook  # noqa: F401  (``repo`` is a fixture)

from quant_signal.application.screener import PRESET_BY_KEY
from quant_signal.quant import playbook_rules as rules

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "playbook_crosscheck", ROOT / "scripts" / "playbook_crosscheck.py"
)
cross = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = cross
SPEC.loader.exec_module(cross)

# Sixty weekdays; D[0] is a Monday, D[4], D[9], ... are Fridays.
D = [date(2021, 3, 1) + timedelta(weeks=n // 5, days=n % 5) for n in range(60)]
REVIEW = D[4]


def listed(rank=1, turnover=80e6, missing="", disposition=False):
    return cross.Listing(turnover, missing, disposition, rank)


def trade(symbol, entry=5, exit=20, ret=0.05, **kwargs):
    return cross.Row(symbol, D[entry], D[exit], ret, **kwargs)


def site(trades=(), listings=None, events=None, unfilled=None, exposure=1.0):
    return cross.Site(
        trades=list(trades),
        unfilled=unfilled or {},
        listings={(REVIEW, symbol): item for symbol, item in (listings or {}).items()},
        events=events or {},
        sessions=D,
        exposure=[exposure] * len(D),
        entry_reviews=D[4::5],
        top_n=20,
        min_turnover=50e6,
        valid_sessions=5,
    )


def only(report):
    assert len(report.differences) == 1, report.differences
    return report.differences[0]


@pytest.mark.parametrize(
    ("listing", "reason"),
    [
        (listed(turnover=40e6, rank=None), cross.LIQUIDITY),
        (None, cross.MISSING),
        (listed(turnover=None, rank=None), cross.MISSING),
        (listed(missing="revenue_surprise", rank=None), cross.MISSING),
        (listed(disposition=True, rank=None), cross.AVOID),
        (listed(rank=None), cross.RANKING),
        (listed(rank=33), cross.RANKING),
        (listed(rank=3), cross.UNEXPLAINED),
    ],
)
def test_research_only_reasons_from_the_listing(listing, reason) -> None:
    listings = {} if listing is None else {"A.TW": listing}
    found = only(cross.compare(site(listings=listings), [trade("A.TW")]))
    assert (found.side, found.reason, found.research_ret) == ("research_only", reason, 0.05)


def test_research_only_reasons_from_trades_events_and_the_market() -> None:
    listings = {"A.TW": listed()}

    def reason(export, row):
        return [d.reason for d in cross.compare(export, [row]).differences if d.side != "site_only"]

    assert reason(site(listings=listings), trade("A.TW", entry=2)) == [cross.OUTSIDE]
    held = site([trade("A.TW", entry=5, exit=30)], listings)
    assert reason(held, trade("A.TW", entry=15)) == [cross.CAPITAL]
    unbought = site(listings=listings, unfilled={"A.TW": [REVIEW]})
    assert reason(unbought, trade("A.TW", entry=7)) == [cross.LIMIT]
    jumped = site(listings=listings, events={"A.TW": {D[5]: 0.099}})
    assert reason(jumped, trade("A.TW")) == [cross.LIMIT]
    assert reason(site(listings=listings, exposure=0.0), trade("A.TW", entry=6)) == [cross.MARKET]
    # A weekly list is good for five sessions after its review.
    stale = replace(site(listings=listings), entry_reviews=[REVIEW])
    assert reason(stale, trade("A.TW", entry=14)) == [cross.REVIEW_DAY]


@pytest.mark.parametrize(
    ("events", "reason"),
    [({}, cross.REVIEW_DAY), ({"A.TW": {D[5]: 0.099}}, cross.LIMIT)],
)
def test_entries_a_few_sessions_apart(events, reason) -> None:
    report = cross.compare(site([trade("A.TW", entry=7)], events=events), [trade("A.TW")])
    assert [(d.side, d.reason) for d in report.differences] == [
        ("research_only", reason),
        ("site_only", reason),
    ]
    assert report.matched == 0


def test_site_only_reasons() -> None:
    def reason(export, research, **kwargs):
        report = cross.compare(export, research, **kwargs)
        return next(d.reason for d in report.differences if d.side == "site_only")

    ours = [trade("A.TW", entry=15)]
    assert reason(site(ours), [trade("A.TW", entry=5, exit=30)]) == cross.CAPITAL
    assert reason(site(ours, events={"A.TW": {D[15]: 0.097}}), []) == cross.LIMIT
    full = [trade("B.TW", entry=10, exit=30), trade("C.TW", entry=10, exit=30)]
    assert reason(site(ours), full, slots=2) == cross.CAPITAL
    thin = replace(site(ours), listings={(D[14], "A.TW"): listed(turnover=20e6)})
    assert reason(thin, []) == cross.LIQUIDITY
    assert reason(site(ours), [trade("B.TW", entry=40, exit=50)]) == cross.REVIEW_DAY
    assert reason(site(ours), [trade("B.TW", entry=15)]) == cross.UNEXPLAINED


@pytest.mark.parametrize(
    ("ours", "events", "reason"),
    [
        (trade("A.TW", exit=25, ret=0.20), {}, cross.REVIEW_DAY),
        (trade("A.TW", exit=21, ret=0.20), {"A.TW": {D[20]: -0.098}}, cross.LIMIT),
        (trade("A.TW", ret=0.20), {"A.TW": {D[10]: None}}, cross.MISSING),
        (trade("A.TW", ret=None, state="void"), {}, cross.MISSING),
        (trade("A.TW", ret=0.20), {}, cross.CAPITAL),
    ],
)
def test_matched_trades_with_different_returns(ours, events, reason) -> None:
    report = cross.compare(site([ours], events=events), [trade("A.TW")])
    found = only(report)
    assert (report.matched, found.side, found.reason) == (1, "return", reason)


def test_within_tolerance_is_no_difference_and_the_period_is_respected() -> None:
    ours = [trade("A.TW", ret=0.059), trade("B.TW", entry=30, exit=40)]
    report = cross.compare(site(ours), [trade("A.TW")], end=D[20])
    assert (report.matched, report.differences) == (1, [])
    assert report.site["trades"] == report.research["trades"] == 1
    assert cross.compare(site(ours[:1]), [trade("A.TW")], tolerance=0.5).differences


def test_summary_matches_the_research_definitions() -> None:
    rows = [trade("A.TW", ret=0.2), trade("B.TW", ret=-0.05), trade("C.TW", ret=-0.15)]
    assert cross.compare(site(), rows).research == {
        "trades": 3,
        "win_rate_pct": 33.3,
        "payoff": 2.0,
        "expectancy_pct": 0.0,
    }


async def test_export_then_compare_round_trip(repo, tmp_path, capsys) -> None:  # noqa: F811
    end = DAYS[-30]  # later prices exist and must not be seen
    out = tmp_path / "site"
    count = await cross.export_replay(repo, rulebook(), out, end=end, no_market_rule=True)
    assert count > 0
    export = cross.load_site(out)
    assert export.sessions[-1] <= end
    assert set(export.exposure) == {1.0}
    assert len(export.trades) == count
    assert export.listings and export.entry_reviews

    research = tmp_path / "research.csv"
    with research.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["symbol", "entry", "exit", "sessions", "ret", "size", "open"])
        for row in export.trades:
            writer.writerow([row.symbol, row.entry, row.exit, 1, row.ret, 0.05, row.open])
    report = cross.compare(export, cross.load_research(research))
    assert (report.matched, report.differences) == (count, [])

    cross.main(
        ["compare", "--site", str(out), "--research", str(research)]
        + ["--out", str(tmp_path / "differences.csv")]
    )
    assert f"{count} 筆" in capsys.readouterr().out
    assert (tmp_path / "differences.csv").read_text("utf-8").startswith("symbol,entry,side")


def test_the_documented_shadow_rulebook_loads(tmp_path) -> None:
    text = (ROOT / "docs" / "playbook.md").read_text("utf-8")
    example = re.search(r"```json\n(.*?)```", text, re.S).group(1)
    for path in (ROOT / "src" / "quant_signal" / "rulebooks").glob("*.json"):
        shutil.copy(path, tmp_path)
    (tmp_path / "example_trial_v1.json").write_text(example, "utf-8")
    books = rules.load_rulebooks(PRESET_BY_KEY, tmp_path)
    added = next(book for book in books if book.id == json.loads(example)["id"])
    assert added.status == "shadow"
    assert rules.describe_rulebook(added)
