"""Run the playbook debate on a few stocks and report what it costs.

    DATABASE_URL=... uv run python scripts/playbook_debate_trial.py 2330,2383
    DATABASE_URL=... uv run python scripts/playbook_debate_trial.py --from-today 20

Uses the configured LLM (real calls, real cost). No HTTP and no quota. The database is only
read: the debate rows are kept in memory, so every run is fresh and nothing a user sees is
written.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys


async def _symbols(repository, args) -> list[str]:
    if args.from_today is None:
        return [item.strip() for item in args.symbols.split(",") if item.strip()]
    from quant_signal.application.playbook import PlaybookService

    today = await PlaybookService(repository).today()
    listed = [entry.symbol for found in today.lists for entry in found.entries]
    return list(dict.fromkeys(listed))[: args.from_today]


def _ratio(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "0/0"


async def trial(args) -> int:
    from quant_signal.application.llm_analysis import create_llm_client
    from quant_signal.application.playbook_debate import create_debate_service
    from quant_signal.infrastructure.db import PostgresQuantRepository, session_factory
    from quant_signal.infrastructure.memory import MemoryQuantRepository
    from quant_signal.settings import get_settings

    create_llm_client(get_settings())  # stop early when no model is configured
    service = create_debate_service()
    store = MemoryQuantRepository()
    totals = dict.fromkeys(
        ("runs", "done", "calls", "input", "output", "retries", "claims", "returned", "dropped"), 0
    )
    seconds = 0.0
    async with session_factory() as session:
        symbols = await _symbols(PostgresQuantRepository(session), args)
    if not symbols:
        print("no symbols to run", file=sys.stderr)
        return 1
    for symbol in symbols:
        try:
            async with session_factory() as session:
                record = await service.run_trial(
                    PostgresQuantRepository(session), symbol, store=store
                )
        except Exception as exc:  # one bad symbol does not stop the measurement
            print(f"{symbol}: not run ({type(exc).__name__}: {exc})")
            continue
        spent = record.tokens or {}
        used = spent.get("totals", {})
        sides = spent.get("sides", {})
        view = record.payload["view"] if record.payload else "-"
        claims = "  ".join(
            f"{name} {c['accepted']}/{c['returned']}/{c['dropped']}" for name, c in sides.items()
        )
        print(
            f"{record.symbol}: {record.status} {record.seconds}s "
            f"calls={used.get('calls', 0)} "
            f"tokens={used.get('input_tokens', 0)}+{used.get('output_tokens', 0)} "
            f"retries={spent.get('retries', 0)} view={view} "
            f"claims(accepted/returned/dropped) {claims}"
        )
        if record.error:
            print(f"    error: {record.error}")
        if args.reasons:
            for reason in spent.get("reasons", []):
                print(f"    {reason}")
        totals["runs"] += 1
        totals["done"] += record.status == "done"
        totals["calls"] += used.get("calls", 0)
        totals["input"] += used.get("input_tokens", 0)
        totals["output"] += used.get("output_tokens", 0)
        totals["retries"] += spent.get("retries", 0)
        for counts in sides.values():
            totals["claims"] += sum(counts.values())
            totals["returned"] += counts["returned"]
            totals["dropped"] += counts["dropped"]
        seconds += record.seconds or 0

    runs = totals["runs"]
    if not runs:
        return 1
    print(
        f"\ntotal: {runs} runs, {totals['done']} done, {seconds:.0f}s "
        f"({seconds / runs:.0f}s a run), {totals['calls']} calls, "
        f"tokens {totals['input']} in + {totals['output']} out "
        f"({totals['input'] // runs} + {totals['output'] // runs} a run)"
    )
    # A retry is a call beyond the three a clean run makes.
    print(f"retried calls: {_ratio(totals['retries'], totals['calls'])}")
    print(f"claims returned: {_ratio(totals['returned'], totals['claims'])}")
    print(f"claims dropped: {_ratio(totals['dropped'], totals['claims'])}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("symbols", nargs="?", help="comma-separated symbols")
    parser.add_argument("--from-today", type=int, metavar="N", help="first N of today's lists")
    parser.add_argument("--reasons", action="store_true", help="print why sentences failed")
    args = parser.parse_args()
    if (args.symbols is None) == (args.from_today is None):
        parser.error("give either symbols or --from-today N")
    if not os.environ.get("DATABASE_URL"):
        print("set DATABASE_URL explicitly; no default database is used", file=sys.stderr)
        return 2
    return asyncio.run(trial(args))


if __name__ == "__main__":
    raise SystemExit(main())
