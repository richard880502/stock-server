"""Check the site's playbook replay against the research arena's trades (docs/playbook.md).

``export`` replays one packaged (or given) rulebook over the stored history of the database in
``DATABASE_URL``, reads only, and writes CSV files into a directory:

    python scripts/playbook_crosscheck.py export --rulebook quarter_line_lists \
        --no-market-rule --start 2019-01-01 --end 2023-12-29 --out /tmp/site

``compare`` needs no database. It matches those trades with a ``trades.py --save`` CSV of the
research arena by symbol and entry date, and gives a reason for every trade only one side has
and every matched pair whose returns differ by more than ``--tolerance`` percentage points:

    python scripts/playbook_crosscheck.py compare --site /tmp/site --setup chips \
        --research /tmp/eta_r3.csv --slots 20 --out /tmp/differences.csv

The reasons are inferred from what the two exports hold; "unexplained" is a real outcome.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from quant_signal.application.playbook import (
    packaged_rulebooks,
    rank_setup,
    review_days,
)
from quant_signal.application.playbook_stats import _add_day, _exposure, _Inputs
from quant_signal.application.screener import PRESET_BY_KEY, snapshot_value
from quant_signal.application.strategy_lab import load_market, panel_state
from quant_signal.domain.playbook import AlwaysMarket, Rulebook
from quant_signal.domain.tw_trading import MAX_DAILY_MOVE
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.playbook_replay import LIMIT_MOVE, History, is_entry_review, replay
from quant_signal.quant.strategy_panel import decode_day

# The research engine's own liquidity floor (arena.MIN_TURNOVER).
RESEARCH_MIN_TURNOVER = 30_000_000

LIQUIDITY = "流動性門檻"
MISSING = "缺值處理"
REVIEW_DAY = "檢查日"
CAPITAL = "資金與單檔上限"
LIMIT = "漲跌停"
RANKING = "名單排序"
AVOID = "避開條件"
MARKET = "大盤規則"
OUTSIDE = "站內歷史範圍外"
UNEXPLAINED = "無法判定"

_FILES = {
    "trades": (
        "setup",
        "symbol",
        "review_date",
        "state",
        "entry",
        "exit",
        "sessions",
        "ret",
        "open",
        "exit_reason",
    ),
    "listings": ("review_date", "setup", "symbol", "turnover", "missing", "disposition", "rank"),
    "events": ("symbol", "day", "ret"),
    "sessions": ("day", "exposure"),
}


# --------------------------------------------------------------------------- export


def _write(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(["" if value is None else value for value in row] for row in rows)


def _listing_rows(rulebook: Rulebook, day: date, payload: bytes) -> list[tuple[Any, ...]]:
    rows = decode_day(payload)
    out = []
    for setup in rulebook.setups:
        preset = PRESET_BY_KEY[setup.preset]
        inputs = [preset["sort"], *preset.get("requires", [])]
        ranked = rank_setup(rulebook, setup, rows)
        for row in rows:
            out.append(
                (
                    day,
                    setup.key,
                    row.symbol,
                    snapshot_value(row, "avg_turnover_20d"),
                    ";".join(key for key in inputs if snapshot_value(row, key) is None),
                    int("disposition" in row.flags),
                    ranked.get(row.symbol),
                )
            )
    return out


def _write_meta(path: Path, meta: dict[str, Any]) -> None:
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")


async def export_replay(
    repository: Any,
    rulebook: Rulebook,
    out: Path,
    *,
    start: date | None = None,
    end: date | None = None,
    no_market_rule: bool = False,
    release: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Replay ``rulebook`` as the statistics job does and write the CSV files into ``out``;
    how many trades were entered. With ``end`` nothing after it is seen, so a trade still open
    then is valued at that day's close, like the research engine."""
    if no_market_rule:
        rulebook = rulebook.model_copy(update={"market": AlwaysMarket(kind="always")})
    state = await panel_state(repository)
    if not state.available or state.report is None:
        raise SystemExit("the stored history is not available")
    batch = state.report.id
    days = await repository.panel_days(batch)
    market = await load_market(repository, state.report, days)
    exposure = await _exposure(repository, rulebook, market.sessions)
    if exposure is None:
        raise SystemExit("the index closes do not reach the last session")

    stop = len(market.sessions) if end is None else bisect_right(market.sessions, end)
    position = {day: index for index, day in enumerate(market.sessions)}
    reviews = set(review_days(market.sessions))
    inputs = _Inputs(rulebook, exposure)
    listings: list[tuple[Any, ...]] = []
    known = {f"{rulebook.id}/{rulebook.version}"}
    for day in days:
        index = position[day]
        if day not in reviews or index >= stop or (start is not None and day < start):
            continue
        if not math.isfinite(exposure[index]):
            continue
        if release is not None:
            await release()
        payload = await repository.load_panel_day(batch, day)
        if payload is None:
            raise SystemExit("the stored history was replaced, run again")
        _add_day([inputs], day, payload, known)
        listings.extend(_listing_rows(rulebook, day, payload))
    if not listings:
        raise SystemExit("no review day in the period")

    sessions = market.sessions[:stop]
    returns = {symbol: series[:stop] for symbol, series in market.daily.items()}
    history = History(
        sessions=sessions,
        returns=returns,
        exposure=exposure[:stop],
        ranks=inputs.ranks,
        avoided=inputs.avoided,
    )
    trades = replay(rulebook, history)

    events = []
    for symbol, series in returns.items():
        quoted = False
        for day, value in zip(sessions, series, strict=True):
            finite = math.isfinite(value)
            quoted = quoted or finite
            if quoted and (not finite or abs(value) >= LIMIT_MOVE):
                events.append((symbol, day, float(value) if finite else None))

    trade_rows = [
        (
            trade.setup,
            trade.symbol,
            trade.review_date,
            trade.state,
            trade.entry_date,
            trade.exit_date,
            trade.sessions,
            None if trade.net_return_pct is None else trade.net_return_pct / 100,
            int(trade.state == "open"),
            trade.exit_reason,
        )
        for trade in trades
        # A pending or unfilled order the market never allowed is no difference to explain.
        if trade.entry_date is not None or (trade.state == "unfilled" and trade.signalled)
    ]
    _write(out / "trades.csv", _FILES["trades"], trade_rows)
    _write(out / "listings.csv", _FILES["listings"], listings)
    _write(out / "events.csv", _FILES["events"], events)
    _write(
        out / "sessions.csv",
        _FILES["sessions"],
        (
            (day, float(value) if math.isfinite(value) else None)
            for day, value in zip(sessions, exposure[:stop], strict=True)
        ),
    )
    listed_days = sorted(inputs.universe)
    entry_reviews, previous = [], None
    for day in listed_days:
        if is_entry_review(rulebook.entry, day, previous):
            entry_reviews.append(day.isoformat())
        previous = day
    meta = {
        "rulebook": rulebook.id,
        "version": rulebook.version,
        "spec_hash": rules.spec_hash(rulebook),
        "batch": str(batch),
        "no_market_rule": no_market_rule,
        "start": None if start is None else start.isoformat(),
        "end": sessions[-1].isoformat(),
        "min_turnover": rulebook.min_turnover,
        "valid_sessions": rulebook.entry.valid_sessions,
        "top_n": {setup.key: setup.top_n for setup in rulebook.setups},
        "entry_reviews": entry_reviews,
    }
    _write_meta(out / "meta.json", meta)
    return sum(1 for row in trade_rows if row[4] is not None)


# --------------------------------------------------------------------------- compare


@dataclass(frozen=True)
class Row:
    """One trade of either side. ``ret`` is a fraction (0.05 = 5%)."""

    symbol: str
    entry: date
    exit: date  # of an open trade: the last day of the data
    ret: float | None
    open: bool = False
    state: str = "closed"


@dataclass(frozen=True)
class Listing:
    turnover: float | None
    missing: str
    disposition: bool
    rank: int | None


@dataclass
class Site:
    """One setup of one export."""

    trades: list[Row]
    unfilled: dict[str, list[date]]  # symbol -> review days of orders that could not be bought
    listings: dict[tuple[date, str], Listing]  # (review day, symbol)
    events: dict[str, dict[date, float | None]]  # limit moves and days without a quote
    sessions: list[date]
    exposure: list[float | None]
    entry_reviews: list[date]
    top_n: int
    min_turnover: float
    valid_sessions: int


@dataclass(frozen=True)
class Difference:
    symbol: str
    entry: date
    side: str  # "site_only", "research_only", "return"
    reason: str
    detail: str
    site_ret: float | None = None
    research_ret: float | None = None


@dataclass
class Report:
    matched: int = 0
    differences: list[Difference] = field(default_factory=list)
    site: dict[str, float | int | None] = field(default_factory=dict)
    research: dict[str, float | int | None] = field(default_factory=dict)


def _day(text: str) -> date:
    return date.fromisoformat(text[:10])


def _number(text: str) -> float | None:
    return float(text) if text else None


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def load_site(directory: Path, setup: str | None = None) -> Site:
    meta = json.loads((directory / "meta.json").read_text("utf-8"))
    setups = list(meta["top_n"])
    if setup is None:
        if len(setups) != 1:
            raise SystemExit(f"choose one with --setup: {', '.join(setups)}")
        setup = setups[0]
    if setup not in setups:
        raise SystemExit(f"unknown setup {setup!r}; the export has {', '.join(setups)}")

    sessions = _read(directory / "sessions.csv")
    days = [_day(row["day"]) for row in sessions]
    trades, unfilled = [], {}
    for row in _read(directory / "trades.csv"):
        if row["setup"] != setup:
            continue
        symbol = row["symbol"].upper()
        if not row["entry"]:
            unfilled.setdefault(symbol, []).append(_day(row["review_date"]))
            continue
        trades.append(
            Row(
                symbol=symbol,
                entry=_day(row["entry"]),
                exit=_day(row["exit"]) if row["exit"] else days[-1],
                ret=_number(row["ret"]),
                open=row["open"] == "1",
                state=row["state"],
            )
        )
    listings = {
        (_day(row["review_date"]), row["symbol"].upper()): Listing(
            turnover=_number(row["turnover"]),
            missing=row["missing"],
            disposition=row["disposition"] == "1",
            rank=int(row["rank"]) if row["rank"] else None,
        )
        for row in _read(directory / "listings.csv")
        if row["setup"] == setup
    }
    events: dict[str, dict[date, float | None]] = {}
    for row in _read(directory / "events.csv"):
        events.setdefault(row["symbol"].upper(), {})[_day(row["day"])] = _number(row["ret"])
    return Site(
        trades=trades,
        unfilled=unfilled,
        listings=listings,
        events=events,
        sessions=days,
        exposure=[_number(row["exposure"]) for row in sessions],
        entry_reviews=[_day(value) for value in meta["entry_reviews"]],
        top_n=meta["top_n"][setup],
        min_turnover=meta["min_turnover"],
        valid_sessions=meta["valid_sessions"],
    )


def load_research(path: Path) -> list[Row]:
    """A ``trades.py --save`` CSV: symbol, entry, exit, sessions, ret, size, open."""
    return [
        Row(
            symbol=row["symbol"].upper(),
            entry=_day(row["entry"]),
            exit=_day(row["exit"]),
            ret=_number(row["ret"]),
            open=row["open"].strip().lower() in ("true", "1"),
        )
        for row in _read(path)
    ]


class _Comparison:
    def __init__(
        self,
        site: Site,
        research: list[Row],
        *,
        window: int,
        research_min_turnover: float,
        slots: int | None,
    ) -> None:
        self.site = site
        self.research = research
        self.window = window
        self.research_min_turnover = research_min_turnover
        self.slots = slots
        self.site_by_symbol = _by_symbol(site.trades)
        self.research_by_symbol = _by_symbol(research)
        self.research_entries = sorted(self.index(row.entry) for row in research)

    def index(self, day: date) -> int:
        """The place of ``day`` in the site's sessions (of the next one when it is not one)."""
        return bisect_left(self.site.sessions, day)

    def events(self, symbol: str, first: int, last: int) -> list[float | None]:
        """Limit moves and missing quotes of the symbol in sessions ``first``..``last``."""
        known = self.site.events.get(symbol, {})
        days = self.site.sessions[max(first, 0) : last + 1]
        return [known[day] for day in days if day in known]

    def near(self, row: Row, others: dict[str, list[Row]]) -> Row | None:
        """The other side's trade in the same stock entered a few sessions earlier or later."""
        at = self.index(row.entry)
        found = [
            other
            for other in others.get(row.symbol, [])
            if other.entry != row.entry and abs(self.index(other.entry) - at) <= self.window
        ]
        return min(found, key=lambda o: abs(self.index(o.entry) - at), default=None)

    def shifted(self, row: Row, other: Row) -> tuple[str, str]:
        first, last = sorted((self.index(row.entry), self.index(other.entry)))
        detail = f"另一邊在 {other.entry} 進場"
        if self.events(row.symbol, first, last - 1):
            return LIMIT, f"{detail}，中間有漲跌停或沒有報價"
        return REVIEW_DAY, detail

    def research_only(self, row: Row) -> tuple[str, str]:
        site = self.site
        earlier = bisect_left(site.entry_reviews, row.entry)
        if earlier == 0:
            return OUTSIDE, "進場日前站內沒有任何檢查日"
        if (other := self.near(row, self.site_by_symbol)) is not None:
            return self.shifted(row, other)
        at = self.index(row.entry)
        if any(o.entry < row.entry <= o.exit for o in self.site_by_symbol.get(row.symbol, [])):
            return CAPITAL, "站內同一檔尚未出場，不重複開倉"
        if any(
            0 < at - self.index(review) <= self.window + 1
            for review in site.unfilled.get(row.symbol, [])
        ):
            return LIMIT, "站內下了單但有效期內買不到"
        review = site.entry_reviews[earlier - 1]
        since = self.index(review)
        if at - since > site.valid_sessions + 1:
            return REVIEW_DAY, f"上一個檢查日 {review} 的名單已過期"
        listing = site.listings.get((review, row.symbol))
        if listing is None:
            return MISSING, f"{review} 的站內快照沒有這檔"
        if listing.turnover is None:
            return MISSING, f"{review} 缺均成交值"
        if listing.turnover < site.min_turnover:
            return LIQUIDITY, f"{review} 均成交值 {listing.turnover:,.0f} 低於站內門檻"
        if listing.disposition:
            return AVOID, f"{review} 為處置股"
        if listing.missing:
            return MISSING, f"{review} 缺 {listing.missing}"
        if listing.rank is None:
            return RANKING, f"{review} 未通過名單篩選"
        if listing.rank > site.top_n:
            return RANKING, f"{review} 名次 {listing.rank}，前 {site.top_n} 名才進場"
        if self.events(row.symbol, since + 1, at):
            return LIMIT, f"{review} 上榜後遇漲跌停或沒有報價"
        exposures = site.exposure[since:at]
        if exposures and all(value == 0 for value in exposures):
            return MARKET, f"{review} 之後大盤規則為空手"
        return UNEXPLAINED, f"{review} 名次 {listing.rank}，站內卻沒有這筆"

    def site_only(self, row: Row) -> tuple[str, str]:
        if (other := self.near(row, self.research_by_symbol)) is not None:
            return self.shifted(row, other)
        if any(o.entry < row.entry <= o.exit for o in self.research_by_symbol.get(row.symbol, [])):
            return CAPITAL, "研究端同一檔尚未出清，不算新的一筆"
        at = self.index(row.entry)
        if self.events(row.symbol, at - 1, at):
            return LIMIT, "研究端當天漲跌停或沒有報價就不追買"
        if self.slots is not None:
            held = sum(1 for o in self.research if o.entry < row.entry < o.exit)
            if held >= self.slots:
                return CAPITAL, f"研究端已持有 {held} 檔"
        review = bisect_left(self.site.entry_reviews, row.entry)
        if review:
            day = self.site.entry_reviews[review - 1]
            listing = self.site.listings.get((day, row.symbol))
            if (
                listing is not None
                and listing.turnover is not None
                and listing.turnover < self.research_min_turnover
            ):
                return LIQUIDITY, f"{day} 均成交值低於研究端門檻"
        place = bisect_left(self.research_entries, at - self.window)
        if place == len(self.research_entries) or self.research_entries[place] > at + self.window:
            return REVIEW_DAY, f"研究端前後 {self.window} 個交易日沒有任何進場"
        return UNEXPLAINED, "研究端沒有買，需查研究端當天的名次與資料"

    def returns(self, site: Row, research: Row) -> tuple[str, str]:
        if site.state == "void":
            return MISSING, "站內記為 void（單日變動超過漲跌幅限制）"
        first, left = self.index(site.entry), self.index(site.exit)
        right = self.index(research.exit)
        if left != right:
            low, high = sorted((left, right))
            detail = f"出場日不同：站內 {site.exit}，研究 {research.exit}"
            if self.events(site.symbol, low - 1, high):
                return LIMIT, detail
            return REVIEW_DAY, detail
        moves = self.events(site.symbol, first + 1, left)
        if any(value is None or abs(value) > MAX_DAILY_MOVE for value in moves):
            return MISSING, "持有期間有缺報價或超過漲跌幅限制的日子"
        return CAPITAL, "進出日相同：研究端持有中依資金加減碼，或站內分批賣出"


def _by_symbol(rows: Iterable[Row]) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = {}
    for row in rows:
        out.setdefault(row.symbol, []).append(row)
    return out


def _summary(rows: Sequence[Row]) -> dict[str, float | int | None]:
    """The figures of ``trades.py``: a win is a return above zero."""
    values = [row.ret for row in rows if row.ret is not None]
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value <= 0]
    payoff = None
    if wins and losses and sum(losses) < 0:
        payoff = round((sum(wins) / len(wins)) / -(sum(losses) / len(losses)), 2)
    return {
        "trades": len(values),
        "win_rate_pct": round(len(wins) / len(values) * 100, 1) if values else None,
        "payoff": payoff,
        "expectancy_pct": round(sum(values) / len(values) * 100, 2) if values else None,
    }


def compare(
    site: Site,
    research: Sequence[Row],
    *,
    start: date | None = None,
    end: date | None = None,
    tolerance: float = 1.0,
    window: int | None = None,
    research_min_turnover: float = RESEARCH_MIN_TURNOVER,
    slots: int | None = None,
) -> Report:
    """Trades entered between ``start`` and ``end``, matched by symbol and entry date.
    ``window`` is how many sessions apart two entries of one stock still count as the same
    signal (the rulebook's ``valid_sessions`` unless given)."""

    def inside(row: Row) -> bool:
        return (start is None or row.entry >= start) and (end is None or row.entry <= end)

    ours = sorted((r for r in site.trades if inside(r)), key=lambda r: (r.entry, r.symbol))
    theirs = sorted((r for r in research if inside(r)), key=lambda r: (r.entry, r.symbol))
    judge = _Comparison(
        site,
        list(research),
        window=site.valid_sessions if window is None else window,
        research_min_turnover=research_min_turnover,
        slots=slots,
    )
    report = Report(site=_summary(ours), research=_summary(theirs))
    mine = {(row.symbol, row.entry): row for row in ours}
    yours = {(row.symbol, row.entry): row for row in theirs}
    for key, row in yours.items():
        if key not in mine:
            reason, detail = judge.research_only(row)
            report.differences.append(
                Difference(*key, "research_only", reason, detail, research_ret=row.ret)
            )
    for key, row in mine.items():
        other = yours.get(key)
        if other is None:
            reason, detail = judge.site_only(row)
            report.differences.append(
                Difference(*key, "site_only", reason, detail, site_ret=row.ret)
            )
            continue
        report.matched += 1
        apart = row.ret is None or other.ret is None
        if apart or abs(row.ret - other.ret) * 100 > tolerance + 1e-9:
            reason, detail = judge.returns(row, other)
            report.differences.append(
                Difference(*key, "return", reason, detail, row.ret, other.ret)
            )
    report.differences.sort(key=lambda item: (item.side, item.entry, item.symbol))
    return report


def format_report(report: Report) -> str:
    lines = [
        f"站內：{json.dumps(report.site, ensure_ascii=False)}",
        f"研究：{json.dumps(report.research, ensure_ascii=False)}",
        f"股票與進場日相同：{report.matched} 筆",
    ]
    titles = {"research_only": "只有研究有", "site_only": "只有站內有", "return": "報酬差過大"}
    for side, title in titles.items():
        found = Counter(item.reason for item in report.differences if item.side == side)
        lines.append(f"{title}：{sum(found.values())} 筆")
        lines += [f"  {reason}：{count}" for reason, count in found.most_common()]
    return "\n".join(lines)


# --------------------------------------------------------------------------- command line


async def _export_from_database(args: argparse.Namespace, rulebook: Rulebook) -> int:
    # Imported here so that comparing needs no database settings.
    from quant_signal.infrastructure.db import PostgresQuantRepository, session_factory

    async with session_factory() as session:
        return await export_replay(
            PostgresQuantRepository(session),
            rulebook,
            args.out,
            start=args.start,
            end=args.end,
            no_market_rule=args.no_market_rule,
            release=session.rollback,
        )


def _rulebook(args: argparse.Namespace) -> Rulebook:
    if args.rulebook_file is not None:
        return rules.parse_rulebook(
            args.rulebook_file.read_text("utf-8"), PRESET_BY_KEY, source=args.rulebook_file.name
        )
    found = [book for book in packaged_rulebooks() if book.id == args.rulebook]
    if args.version is not None:
        found = [book for book in found if book.version == args.version]
    if not found:
        raise SystemExit(f"no packaged rulebook {args.rulebook!r} of that version")
    return found[-1]


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = out.add_subparsers(dest="command", required=True)

    export = commands.add_parser("export", help="replay a rulebook into CSV files")
    which = export.add_mutually_exclusive_group(required=True)
    which.add_argument("--rulebook", help="id of a packaged rulebook")
    which.add_argument("--rulebook-file", type=Path, help="a rulebook JSON file")
    export.add_argument("--version", type=int, help="default: the newest")
    export.add_argument("--no-market-rule", action="store_true")
    export.add_argument("--start", type=date.fromisoformat)
    export.add_argument("--end", type=date.fromisoformat)
    export.add_argument("--out", type=Path, required=True, help="directory")

    check = commands.add_parser("compare", help="compare an export with a research CSV")
    check.add_argument("--site", type=Path, required=True, help="directory made by export")
    check.add_argument("--research", type=Path, required=True, help="CSV of trades.py --save")
    check.add_argument("--setup", help="needed when the rulebook has several")
    check.add_argument("--start", type=date.fromisoformat)
    check.add_argument("--end", type=date.fromisoformat)
    check.add_argument("--tolerance", type=float, default=1.0, help="percentage points")
    check.add_argument("--window", type=int, help="sessions; default: valid_sessions")
    check.add_argument("--research-min-turnover", type=float, default=RESEARCH_MIN_TURNOVER)
    check.add_argument("--slots", type=int, help="positions the research strategy can hold")
    check.add_argument("--out", type=Path, help="CSV of every difference")
    return out


def main(argv: Sequence[str] | None = None) -> None:
    args = parser().parse_args(argv)
    if args.command == "export":
        count = asyncio.run(_export_from_database(args, _rulebook(args)))
        print(f"{count} trades written to {args.out}")
        return
    report = compare(
        load_site(args.site, args.setup),
        load_research(args.research),
        start=args.start,
        end=args.end,
        tolerance=args.tolerance,
        window=args.window,
        research_min_turnover=args.research_min_turnover,
        slots=args.slots,
    )
    print(format_report(report))
    if args.out is not None:
        names = list(Difference.__dataclass_fields__)
        _write(args.out, names, ([getattr(d, n) for n in names] for d in report.differences))


if __name__ == "__main__":
    main()
