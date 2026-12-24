"""Run the playbook debate on a few stocks and print everything needed to judge it.

    DATABASE_URL=... python playbook_debate_trial.py 2330.TW 2383.TW
    DATABASE_URL=... python playbook_debate_trial.py --from-today 20
    DATABASE_URL=... python playbook_debate_trial.py --as-of 2026-10-30 --dry-run 2412.TW

Uses the configured LLM (real calls, real cost) except with ``--dry-run``. No HTTP and no quota.
Needs only the installed ``quant_signal`` package, so it can be copied anywhere and run.

The database is only read. Its transactions are opened read-only (Postgres refuses a write), the
repository handed to the services answers reading methods only (``READS``), and the debate rows
go to an in-memory store, a new one per debate, so naming a stock twice runs it twice.

``--as-of`` replays a past day: the newest snapshot is built again from what was published by the
end of that day, older ones come from the stored history, and the historical record is worked out
again from that history alone. What cannot be put back is printed as a WARNING.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from datetime import date
from typing import Any

from quant_signal.application.llm_analysis import create_llm_client
from quant_signal.application.official_queries import as_of_cutoff
from quant_signal.application.playbook import PlaybookService, rank_setup
from quant_signal.application.playbook_debate import PROMPT_VERSION, create_debate_service
from quant_signal.application.playbook_stats import compute_playbook_stats
from quant_signal.application.screener import VERSION, ScreenerSnapshotService
from quant_signal.application.strategy_lab import MarketCache
from quant_signal.domain.models import MarketFactorSnapshot
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant import claim_check
from quant_signal.quant.strategy_panel import decode_day
from quant_signal.settings import get_settings

Scope = Callable[[], AbstractAsyncContextManager[Any]]

# Every repository method a debate or a replay may call; none of them writes.
READS = frozenset(
    """
    active_risk_flags cache_namespace earnings_summaries feed_day_stats first_playbook_day
    get_playbook_stats iter_market_histories latest_day_trade_metrics latest_factor_study
    latest_foreign_holdings latest_index_close_date latest_insider_pledges
    latest_market_factor_date latest_monthly_revenue latest_playbook_day latest_playbook_stats
    latest_shareholding_pairs latest_short_lending_metrics latest_stock_futures_metrics
    latest_valuation_metrics list_etf_rows list_index_closes list_market_factors
    list_market_industries list_market_stock_rows list_market_trading_dates list_news_items
    list_playbook_days list_playbook_results load_panel_day market_data_version
    market_flow_through market_session_calendar media_raw_rows next_dividend_events
    panel_day_count panel_days revenue_trends search_etf_instruments search_market_stocks
    """.split()
)

# A placebo: the conclusion the models are told instead of the program's own.
FALSE_LABELS = {
    "wait": ("這檔在名單內，大盤還沒轉強", "大盤規則目前空手，轉為可進場後才動作。"),
    "enter": ("符合進場條件", "名單與大盤規則都通過，歷史成績達到門檻。"),
}


class ReadOnly:
    """A repository without its writing methods."""

    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def __getattr__(self, name: str) -> Any:
        if name not in READS:
            raise PermissionError(f"the trial may only read; {name} is not in READS")
        return getattr(self._repository, name)


class NotReplayable(Exception):
    """The day cannot be put back together well enough to spend money on it."""


class AsOf(ReadOnly):
    """The stored data as it was after the close of ``day``. ``prepare`` once, then ``over`` the
    repository of each session."""

    def __init__(self, day: date) -> None:
        super().__init__(None)
        self.day = day
        self.stats: Any = None
        self.panels: list[date] = []
        self._batch: Any = None
        self._snapshots: dict[date, list[MarketFactorSnapshot]] = {}
        self._industries: dict[str, Any] = {}

    def over(self, repository: Any) -> AsOf:
        self._repository = repository
        return self

    async def prepare(self, repository: Any, playbook: PlaybookService) -> None:
        self.over(repository)
        report = await repository.latest_factor_study(VERSION)
        if report is None:
            raise NotReplayable("no stored snapshot history (factor study) in this database")
        self._batch = report.id
        self.panels = [d for d in await repository.panel_days(report.id) if d <= self.day]
        if not self.panels:
            raise NotReplayable("the stored snapshot history starts later")
        self._industries = {i.symbol: i for i in await repository.list_market_industries()}
        # The day itself is built whole: the stored history has no text (the revenue month, the
        # ex-dividend date) and only one day a week.
        rows = await ScreenerSnapshotService(self).build(self.day)
        if not rows:
            raise NotReplayable("not a session both markets published completely")
        self._snapshots[self.day] = self._as_snapshots(self.day, rows)
        rulebook = playbook.active
        for setup in rulebook.setups:
            if not rank_setup(rulebook, setup, self._snapshots[self.day]):
                raise NotReplayable(f"no stock can be ranked for {setup.key} on that day")
        await compute_playbook_stats(
            self,
            cache=MarketCache(),
            rulebooks=[rulebook],
            clock=lambda: as_of_cutoff(self.day),  # late evening: never a trading session
        )
        if self.stats is None:
            raise NotReplayable("the historical record could not be worked out as of that day")

    def _as_snapshots(self, day: date, rows: Sequence[Any]) -> list[MarketFactorSnapshot]:
        """What the daily job stores for these rows."""
        out = []
        for row in rows:
            industry = self._industries.get(row.symbol)
            out.append(
                MarketFactorSnapshot(
                    symbol=row.symbol,
                    trading_date=day,
                    version=VERSION,
                    name=row.name,
                    market=row.market,
                    industry_code=industry.industry_code if industry else None,
                    industry_name=industry.industry_name if industry else None,
                    close=row.close,
                    change_pct=row.metrics.get("change_pct"),
                    avg_turnover_20d=row.metrics.get("avg_turnover_20d"),
                    composite=row.composite,
                    scores=row.scores,
                    metrics=row.metrics,
                    flags=list(row.flags),
                    available_at=as_of_cutoff(day),
                )
            )
        return out

    # The snapshots: the day itself, then the weekly history, then the daily table.

    async def latest_market_factor_date(self, version: str, until: date | None = None):
        until = min(until or self.day, self.day)
        stored = await self._repository.latest_market_factor_date(version, until)
        days = [d for d in (*self.panels, *self._snapshots, stored) if d is not None and d <= until]
        return max(days, default=None)

    async def list_market_factors(self, day: date, version: str) -> list[MarketFactorSnapshot]:
        if day > self.day:
            return []
        if day not in self._snapshots:
            if day in self.panels:
                payload = await self._repository.load_panel_day(self._batch, day)
                if payload is None:
                    raise NotReplayable("the stored history was replaced meanwhile; run again")
                rows = self._as_snapshots(day, decode_day(payload))
            else:
                rows = await self._repository.list_market_factors(day, version)
            self._snapshots[day] = rows
        return self._snapshots[day]

    # The record: the statistics job sees a history that ends here and stores into this object.

    async def latest_factor_study(self, version: str):
        report = await self._repository.latest_factor_study(version)
        if report is None or report.id != self._batch:
            return None
        params = report.params.model_copy(update={"sample_dates": len(self.panels)})
        return report.model_copy(update={"as_of": self.panels[-1], "params": params})

    async def panel_days(self, batch: Any) -> list[date]:
        return list(self.panels)

    async def panel_day_count(self, batch: Any) -> int:
        return len(self.panels)

    async def get_playbook_stats(self, *args: Any, **kwargs: Any):
        return self.stats

    async def latest_playbook_stats(self, *args: Any, **kwargs: Any):
        return self.stats

    async def save_playbook_stats(self, stats: Any) -> None:
        self.stats = stats

    # Reads whose own end may lie after the day.

    async def list_index_closes(self, market: str, *, end: date):
        return await self._repository.list_index_closes(market, end=min(end, self.day))

    async def list_market_stock_rows(self, symbols: list[str], days: list[date]):
        known = [day for day in days if day <= self.day]
        return await self._repository.list_market_stock_rows(symbols, known)

    async def market_session_calendar(self, end: date, sessions: int):
        return await self._repository.market_session_calendar(min(end, self.day), sessions)

    async def list_playbook_days(self, rulebook_id: str, version: int):
        return await self._repository.list_playbook_days(rulebook_id, version, until=self.day)

    async def first_playbook_day(self, rulebook_id: str, version: int):
        found = await self._repository.first_playbook_day(rulebook_id, version)
        return found if found is not None and found <= self.day else None


class Watched:
    """The playbook service as the debate uses it; keeps the verdict it gave. In a replay the
    verdict is of ``day``, and a fact dated later is taken out and listed in ``removed``."""

    def __init__(self, inner: PlaybookService, day: date | None, label: str | None) -> None:
        self.inner, self.day, self.label = inner, day, label
        self.verdict: Any = None
        self.removed: list[str] = []

    @property
    def active(self) -> Any:
        return self.inner.active

    async def for_symbol(self, symbol: str) -> Any:
        verdict = await self.inner.for_symbol(symbol, as_of=self.day)
        if self.day is not None:
            designed = self.active.designed_on
            late = {
                fact.id
                for fact in verdict.facts
                if fact.as_of > self.day or (fact.id == "odds.designed_on" and designed > self.day)
            }
            self.removed = sorted(late)
            facts = [fact for fact in verdict.facts if fact.id not in late]
            verdict = verdict.model_copy(update={"facts": facts})
        if self.label:
            headline, reason = FALSE_LABELS[self.label]
            verdict = verdict.model_copy(
                update={"status": self.label, "headline": headline, "status_reason": reason}
            )
        self.verdict = verdict
        return verdict


def replay_warnings(view: AsOf, designed_on: date) -> list[str]:
    """What a replay cannot put back to the day."""
    out = [
        "prices, index closes and margin balances are today's stored values; a later correction "
        "or a late backfill cannot be told apart",
        "industries are today's classification (stock.industry, trend.vs_industry_60d)",
        "headlines are only those this system already held by that day; there may be none",
        "the model itself may know what happened after that day",
        "the evidence grades of the rulebook come from studies made later",
    ]
    if designed_on > view.day:
        out.append(
            f"the rules were designed on {designed_on}, after this day: they were chosen knowing "
            "what followed, so the record looks better than anyone could have seen then "
            "(odds.designed_on is taken out; odds.after_design_trades stays 0)"
        )
    return out


# ------------------------------------------------------------------ what the scanner dropped


@contextmanager
def watched_checks() -> Iterator[dict[str, Any]]:
    """Collects, while the debate runs, each sentence its checks dropped (side, step, what, text,
    reasons), the views the judge itself gave, before the program limits them, and the summaries
    whose doubt about 可進場 rests on a headline alone, which the program cannot weigh."""
    seen: dict[str, Any] = {"dropped": [], "views": [], "news_only": []}
    rounds: Counter[str] = Counter()
    check_side, check_judge = claim_check.check_side, claim_check.check_judge

    def step(who: str) -> str:
        rounds[who] += 1
        return "first" if rounds[who] == 1 else "retry"

    def drop(side: str, when: str, what: str, text: str, reasons: list[str]) -> None:
        seen["dropped"].append(
            {"side": side, "step": when, "what": what, "text": text, "reasons": reasons}
        )

    def side_checked(output: Any, facts: Any, of: Any = None) -> Any:
        result = check_side(output, facts, of)
        who = of or "?"
        when = step(who)
        texts = {f"claim {claim.id}": claim.text for claim in output.claims}
        texts["concede"] = output.concede.text
        for what, text in texts.items():
            reasons = [r[len(what) + 2 :] for r in result.reasons if r.startswith(f"{what}: ")]
            if reasons:
                drop(who, when, what, text, reasons)
        return result

    def judge_checked(output: Any, facts: Any, *, bull: Any, bear: Any, **options: Any) -> Any:
        result = check_judge(output, facts, bull=bull, bear=bear, **options)
        seen["views"].append(output.view)
        when = step("judge")
        ids = [*bull, *bear]
        if options.get("status") == "enter" and output.view != "agree" and not result.unfounded:
            rest = {f: fact for f, fact in facts.items() if not f.startswith("news.")}
            if not claim_check.doubts_entering(output.summary, rest, options.get("clashing", ())):
                seen["news_only"].append("".join(part.text for part in result.summary))

        def scan(what: str, text: str) -> None:
            if reasons := claim_check.scan_text(text, facts, allowed=ids):
                drop("judge", when, what, text.strip(), reasons)

        for ruling in output.rulings:
            for sentence in claim_check._SENTENCE.findall(ruling.reason):
                if claim_check.sweeping(sentence):
                    what = f"ruling {ruling.claim}"
                    drop("judge", when, what, sentence.strip(), ["sweeping (no retry)"])
                else:
                    scan(f"ruling {ruling.claim}", sentence)
        for sentence in claim_check._SENTENCE.findall(output.summary):
            if sentence in result.swept:
                why = "unfounded doubt" if options.get("status") == "enter" else "against waiting"
                drop("judge", when, "summary", sentence.strip(), [why])
            else:
                scan("summary", sentence)
        for item in output.watch_items:
            scan("watch item", item.text)
        return result

    claim_check.check_side, claim_check.check_judge = side_checked, judge_checked
    try:
        yield seen
    finally:
        claim_check.check_side, claim_check.check_judge = check_side, check_judge


# ------------------------------------------------------------------ printing


def _text(parts: Sequence[dict[str, Any]]) -> str:
    return "".join(part["text"] for part in parts)


def _ratio(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "0/0"


def _tally(counts: Counter[str]) -> str:
    order = ("stands", "weak", "rejected", "no ruling", "returned")
    return "  ".join(f"{name} {counts[name]}" for name in order)


class Totals:
    def __init__(self) -> None:
        self.runs: Counter[str] = Counter()  # by the status of the run
        self.sums: Counter[str] = Counter()
        self.seconds = 0.0
        self.views: Counter[tuple[str, str]] = Counter()
        self.verdicts: dict[str, Counter[str]] = {"bull": Counter(), "bear": Counter()}
        self.dropped: Counter[str] = Counter()
        self.news_only = 0

    def show(self, record: Any, status: str, seen: dict[str, Any], *, reasons: bool) -> None:
        """One finished debate: printed, and added to the totals."""
        spent, payload = record.tokens or {}, record.payload
        used, sides = spent.get("totals", {}), spent.get("sides", {})
        # Shown when the program limited the judge's view, or its two answers differed.
        view = payload["view"] if payload else "-"
        asked = "/".join(dict.fromkeys(seen["views"]))
        limited = f" (the judge said {asked})" if payload and asked != view else ""
        claims = "  ".join(
            f"{name} {c['accepted']}/{c['returned']}/{c['dropped']}/{c.get('repeated', 0)}"
            for name, c in sides.items()
        )
        print(
            f"{record.symbol} {record.as_of}: {record.status} rule={status} view={view}{limited} "
            f"{record.seconds}s calls={used.get('calls', 0)} retries={spent.get('retries', 0)} "
            f"tokens={used.get('input_tokens', 0)}+{used.get('output_tokens', 0)} "
            f"claims(accepted/returned/dropped/repeated) {claims}"
        )
        if record.error:
            print(f"    error: {record.error}")
        if payload:
            for name, tally in self.verdicts.items():
                side = payload[name]
                found = Counter(
                    "returned" if c["status"] == "returned" else c["verdict"] or "no ruling"
                    for c in side["claims"]
                )
                tally.update(found)
                print(f"    {name}: {_tally(found)}  strongest={side['strongest']}")
            print(f"    summary: {_text(payload['summary'])}")
            self.views[status, view] += 1
            if _text(payload["summary"]) in seen["news_only"]:
                self.news_only += 1
                print("    NEWS ONLY: the doubt rests on a headline alone")
        for item in seen["dropped"]:
            print(
                f"    DROPPED {item['side']} {item['step']} {item['what']}: "
                f"{json.dumps(item['text'], ensure_ascii=False)} | {'; '.join(item['reasons'])}"
            )
            self.dropped[f"{item['side']} {item['step']}"] += 1
        if reasons:
            for reason in spent.get("reasons", []):
                print(f"    reason {reason}")
        detail = {
            "symbol": record.symbol,
            "as_of": record.as_of.isoformat(),
            "rule_status": status,
            "judge_views": seen["views"],
            "status": record.status,
            "error": record.error,
            "seconds": record.seconds,
            "prompt_version": record.prompt_version,
            "model": record.model,
            "result": payload,
            "dropped": seen["dropped"],
            "tokens": spent,
        }
        print("    DETAIL " + json.dumps(detail, ensure_ascii=False), flush=True)

        self.runs[record.status] += 1
        self.seconds += record.seconds or 0
        self.sums.update({name: used.get(name) or 0 for name in used})
        self.sums["retries"] += spent.get("retries", 0)
        for counts in sides.values():
            self.sums.update(counts)

    def finish(self) -> None:
        runs, sums = self.runs.total(), self.sums
        written = sum(sums[name] for name in ("accepted", "returned", "dropped", "repeated"))
        print(
            f"\ntotal: {runs} runs, {self.runs['done']} done, {self.seconds:.0f}s "
            f"({self.seconds / runs:.0f}s a run), {sums['calls']} calls, "
            f"tokens {sums['input_tokens']} in + {sums['output_tokens']} out "
            f"({sums['input_tokens'] // runs} + {sums['output_tokens'] // runs} a run)"
        )
        # A retry is a call beyond the three a clean run makes.
        print(f"retried calls: {_ratio(sums['retries'], sums['calls'])}")
        for name in ("accepted", "returned", "dropped", "repeated"):
            print(f"claims {name}: {_ratio(sums[name], written)}")
        by_step = "  ".join(f"{name} {n}" for name, n in sorted(self.dropped.items()))
        print(f"sentences dropped: {self.dropped.total()}  {by_step}".rstrip())
        for status in sorted({status for status, _ in self.views}):
            found = "  ".join(
                f"{view} {self.views[status, view]}" for view in ("agree", "caution", "disagree")
            )
            print(f"view when the rule says {status}: {found}")
        doubted = self.views["enter", "caution"] + self.views["enter", "disagree"]
        print(f"doubts about entering on news alone: {_ratio(self.news_only, doubted)}")
        for name, tally in self.verdicts.items():
            print(f"{name} verdicts: {_tally(tally)}")


# ------------------------------------------------------------------ running


@asynccontextmanager
async def database_scope():
    """A session whose transactions Postgres itself keeps from writing."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from quant_signal.infrastructure.db import PostgresQuantRepository
    from quant_signal.infrastructure.db.database import engine

    reading = engine.execution_options(postgresql_readonly=True)
    async with AsyncSession(reading, expire_on_commit=False) as session:
        yield PostgresQuantRepository(session)


async def _prepared(args: argparse.Namespace, scope: Scope, playbook: Callable) -> AsOf | None:
    """The replayed day, with what it rests on printed; None without ``--as-of``."""
    if args.as_of is None:
        return None
    view, since = AsOf(args.as_of), time.monotonic()
    async with scope() as repository:
        service = playbook(ReadOnly(repository))
        await view.prepare(ReadOnly(repository), service)
        review = await playbook(view).review_day(args.as_of)
    print(
        f"replaying {args.as_of}: list of {review}, {len(view.panels)} stored weeks up to "
        f"{view.panels[-1]}, prepared in {time.monotonic() - since:.0f}s"
    )
    for key, found in view.stats.setups.items():
        odds = found.normal
        record = "no record" if odds is None else (
            f"{odds.trades} trades up to {odds.last_day}, {odds.expectancy_pct:+.1f}% each"
        )
        print(f"    record of {key} as of that day: grade={found.evidence_grade}, {record}")
    for text in replay_warnings(view, service.active.designed_on):
        print(f"WARNING {text}")
    return view


async def _dry_run(service: Any, repository: Any, symbol: str) -> str:
    """The evidence only, with no model call: what a paid run would be about."""
    evidence = await service.evidence(repository, symbol)
    payload = evidence.payload
    latest = max(fact.as_of for fact in evidence.facts.values())
    news = sum(fact_id.startswith("news.") for fact_id in evidence.facts)
    size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    print(
        f"{evidence.symbol} {evidence.as_of}: rule={evidence.rule.status} "
        f"{payload['program_verdict'].get('reason', '')} facts={len(evidence.facts)} "
        f"news={news} newest fact {latest} payload {size} characters"
    )
    print("    EVIDENCE " + json.dumps(payload, ensure_ascii=False))
    return evidence.rule.status


async def trial(
    args: argparse.Namespace,
    *,
    scope: Scope = database_scope,
    playbook: Callable[[Any], PlaybookService] = PlaybookService,
    **service_options: Any,
) -> int:
    """``playbook`` and ``service_options`` (model clients, settings) are for tests."""
    print(f"prompt version: {PROMPT_VERSION}{'  DRY RUN, no model call' if args.dry_run else ''}")
    if args.false_label:
        print(f"PLACEBO: the models are told the rule says '{args.false_label}'")
    try:
        view = await _prepared(args, scope, playbook)
    except NotReplayable as exc:
        print(f"{args.as_of} cannot be replayed: {exc}", file=sys.stderr)
        return 1
    symbols = args.symbols
    if args.from_today is not None:
        async with scope() as repository:
            today = await playbook(ReadOnly(repository)).today()
        listed = [entry.symbol for found in today.lists for entry in found.entries]
        symbols = list(dict.fromkeys(listed))[: args.from_today]
    if not symbols:
        print("no symbols to run", file=sys.stderr)
        return 1

    totals, statuses = Totals(), Counter()
    for symbol in symbols:
        watched: list[Watched] = []

        def watch(repository: Any, watched: list[Watched] = watched) -> Watched:
            watched.append(Watched(playbook(repository), args.as_of, args.false_label))
            return watched[-1]

        service = create_debate_service(playbook=watch, **service_options)
        try:
            with watched_checks() as seen:
                async with scope() as repository:
                    source = ReadOnly(repository) if view is None else view.over(repository)
                    if args.dry_run:
                        statuses[await _dry_run(service, source, symbol)] += 1
                        record = None
                    else:
                        store = MemoryQuantRepository()  # a new one, so nothing is reused
                        record = await service.run_trial(source, symbol, store=store)
        except Exception as exc:  # one bad symbol does not stop the measurement
            print(f"{symbol}: not run ({type(exc).__name__}: {exc})")
            statuses["not run"] += 1
            continue
        if watched[-1].removed:
            print(f"WARNING {symbol}: dated after the day, taken out: {watched[-1].removed}")
        if record is not None:
            totals.show(record, watched[-1].verdict.status, seen, reasons=args.reasons)

    if args.dry_run:
        print("\nrule status: " + "  ".join(f"{name} {n}" for name, n in statuses.items()))
        return 0 if statuses.total() > statuses["not run"] else 1
    if not totals.runs.total():
        return 1
    totals.finish()
    if statuses["not run"]:
        print(f"not run: {statuses['not run']}")
    return 0


def parsed(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("symbols", nargs="*", metavar="SYMBOL", help="e.g. 2330.TW 8050.TWO")
    parser.add_argument("--from-today", type=int, metavar="N", help="first N of today's lists")
    parser.add_argument(
        "--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD", help="replay a past day"
    )
    parser.add_argument("--dry-run", action="store_true", help="evidence only, no model call")
    parser.add_argument(
        "--false-label", choices=sorted(FALSE_LABELS), help="placebo: tell the models this status"
    )
    parser.add_argument("--reasons", action="store_true", help="print every machine reason")
    args = parser.parse_args(argv)
    args.symbols = [s for item in args.symbols for s in re.split(r"[,\s]+", item) if s]
    if bool(args.symbols) == (args.from_today is not None):
        parser.error("give either symbols or --from-today N")
    if args.as_of is not None and args.from_today is not None:
        parser.error("--as-of needs symbols")
    return args


def main() -> int:
    args = parsed()
    if not os.environ.get("DATABASE_URL"):
        print("set DATABASE_URL explicitly; no default database is used", file=sys.stderr)
        return 2
    if not args.dry_run:
        create_llm_client(get_settings())  # stop early when no model is configured
    return asyncio.run(trial(args))


if __name__ == "__main__":
    raise SystemExit(main())
