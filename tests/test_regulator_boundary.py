"""Regulator notices are display and counting only: they never reach an AI prompt, an evidence
bundle, a sentiment score, a media-attention count or a screener metric.

Each path that media headlines flow into is run twice, on a repository that holds regulator
notices (and the regulator feed states) and on one that does not, and must answer the same.
A structural test then pins which modules may know the regulator layer at all.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from media_support import NOW, FakeLLM, Transport, make_service, seeded_repo
from paper_proposal_support import real_context
from paper_support import THU, market_repo
from regulator_support import notice

import quant_signal
from quant_signal.application.llm_analysis import select_news_items
from quant_signal.application.news_media_queries import MediaService
from quant_signal.application.news_sync import NewsSentimentSyncService  # noqa: F401
from quant_signal.application.official_evidence import build_official_blocks
from quant_signal.application.screener import screener_meta_factors, screener_meta_metrics
from quant_signal.application.services import NewsSentimentService
from quant_signal.domain.media import FeedState
from quant_signal.infrastructure.memory import MemoryQuantRepository

AS_OF = date(2026, 11, 27)
TITLE = "台積電股份有限公司違反證券交易法處分案，核處新臺幣 600 萬元罰鍰"
FSC_FEEDS = (
    "https://www.fsc.gov.tw/RSS/Messages?serno=201202290003&language=chinese",
    "https://www.fsc.gov.tw/RSS/Messages?serno=201202290009&language=chinese",
)
AI_HOSTS = ["cna.com.tw", "fsc.gov.tw", "www.fsc.gov.tw", "fsc"]
SEEN = datetime(2026, 11, 27, 2, 0, tzinfo=UTC)


async def add_regulator_layer(
    repo: MemoryQuantRepository, symbol: str = "2330.TW", *, notices: bool = True
) -> None:
    """Notices (one penalty naming ``symbol``, one press release) and two polled feeds."""
    await repo.upsert_regulator_notices(
        [
            notice("penalty", "10", TITLE, AS_OF, SEEN, [symbol]),
            notice("press", "11", "金管會公布台積電相關新聞稿", AS_OF, SEEN),
            *[
                notice("penalty", str(20 + n), f"{TITLE} {n}", AS_OF - timedelta(days=n), SEEN)
                for n in range(1, 30)
            ],
        ]
        if notices
        else []
    )
    for kind_source, url in zip(("fsc:penalty", "fsc:press"), FSC_FEEDS, strict=True):
        await repo.save_feed_state(
            FeedState(
                url=url,
                source=kind_source,
                last_attempt_at=SEEN,
                last_ok_at=SEEN,
                first_ok_at=datetime(2026, 1, 5, 2, tzinfo=UTC),
                last_status="ok",
                requests_day=NOW.date(),
                requests_count=9_999,
            )
        )


# --- media: raw rows, aggregates, attention, tone, feed health, coverage -------------------------


async def test_the_media_layer_answers_the_same_with_and_without_notices() -> None:
    async def run(with_notices: bool, *, states_only: bool = False) -> dict:
        repo, llm = await seeded_repo(), FakeLLM()
        if with_notices or states_only:
            await add_regulator_layer(repo, notices=not states_only)
        service = make_service(repo, Transport(), llm)
        report = await service.run_cycle(NOW)
        media = MediaService(repo, now=NOW + timedelta(hours=1))
        return {
            # including requests_today: 9,999 regulator requests must not show up in it
            "report": report.__dict__,
            "rows": sorted(r.model_dump_json() for r in repo._nm_feed().values()),
            "daily": sorted(r.model_dump_json() for r in repo._nm_daily().values()),
            "stock": (await media.stock("2330.TW", as_of=date(2026, 11, 29))).model_dump(),
            "market": (await media.market(as_of=date(2026, 11, 29))).model_dump(),
            # the ids are random per call; everything else the model was shown must match
            "llm": [
                [{k: v for k, v in row.items() if k != "id"} for row in call["headlines"]]
                for call in llm.calls
            ],
        }

    plain, with_notices = await run(False), await run(True)
    assert plain["rows"], "the control run must have media rows to compare"
    assert plain["report"]["requests_today"] < 100
    assert with_notices == plain
    # the shared state table alone (feed states of the commission, no notices) changes nothing
    assert await run(False, states_only=True) == plain


async def test_notices_alone_give_no_media_attention_tone_or_coverage() -> None:
    repo = await seeded_repo()
    await add_regulator_layer(repo)
    media = MediaService(repo, now=NOW + timedelta(hours=1))
    stock = await media.stock("2330.TW", as_of=AS_OF)
    assert (stock.today.count, stock.window.count, stock.headlines) == (0, 0, [])
    assert not any(point.count for point in stock.history)
    assert stock.attention.level == "unknown" and stock.tone.label is None
    assert stock.coverage == "none"
    market = await media.market(as_of=AS_OF)
    assert market.most_covered == [] and market.most_bullish == [] and market.most_bearish == []
    assert market.data_through is None
    # the regulator's polled feeds are not media feeds: no health row for them either
    assert all("fsc" not in feed.source for feed in market.feeds)
    # their first poll does not start the media coverage clock
    assert await repo.news_feed_first_ok(NOW) is None
    assert await repo.media_raw_rows(start=NOW - timedelta(days=400), end=NOW) == []
    assert await repo.news_daily_as_of(AS_OF - timedelta(days=60), AS_OF, NOW) == []


async def test_the_media_poll_budget_ignores_the_regulator_requests() -> None:
    repo = await seeded_repo()
    await add_regulator_layer(repo)  # 9,999 "requests today" on the regulator feeds
    transport = Transport()
    await make_service(repo, transport, None).run_cycle(NOW)
    assert len(transport.requests) == 5  # every media feed was still polled


# --- sentiment score -----------------------------------------------------------------------------


async def test_notices_never_become_a_sentiment_score() -> None:
    repo = await seeded_repo()
    await add_regulator_layer(repo)
    assert await repo.list_news_items("2330.TW", end=AS_OF, start=AS_OF - timedelta(days=30)) == []
    try:
        snapshot = await NewsSentimentService(repo).analyze("2330.TW", as_of=AS_OF)
    except ValueError:  # no articles at all
        return
    assert snapshot.article_count == 0 and snapshot.top_headlines == []


async def test_notices_are_never_classified_by_the_model() -> None:
    repo, llm = await seeded_repo(), FakeLLM()
    await add_regulator_layer(repo)
    report = await make_service(repo, Transport({}), llm).run_cycle(NOW)
    assert llm.calls == [] and report.classified == 0 and report.backlog_after == 0
    assert await repo.feed_news_unclassified(NOW - timedelta(days=400), 100) == []


# --- AI prompt and evidence ----------------------------------------------------------------------


async def test_notices_never_reach_the_ai_news_selection() -> None:
    repo = await seeded_repo()
    await add_regulator_layer(repo)
    # even a host list that names the regulator itself lets nothing through
    assert await select_news_items(repo, "2330.TW", AS_OF, ai_input_hosts=AI_HOSTS) == []
    assert await select_news_items(repo, "2330.TW", AS_OF, ai_input_hosts=[]) == []


async def test_notices_never_enter_the_evidence_bundle() -> None:
    repo = await market_repo()
    await add_regulator_layer(repo, "1101.TW")
    await repo.upsert_regulator_notices(
        [notice("penalty", "99", "台泥違反證券交易法處分案", THU, SEEN, ["1101.TW"])]
    )
    context = await real_context(repo, "1101.TW")
    dump = json.dumps(context.model_dump(mode="json"), ensure_ascii=False, default=str)
    for needle in ("fsc.gov.tw", "違反證券交易法處分案", "台泥違反", TITLE, "regulator", "裁罰"):
        assert needle not in dump
    blocks = await build_official_blocks(repo, "1101.TW", THU)
    # no media coverage of this stock: the block is absent, not filled from the notices
    assert not blocks["media_attention"]
    assert "fsc.gov.tw" not in json.dumps(blocks, ensure_ascii=False, default=str)


# --- screener -------------------------------------------------------------------------------------


def test_the_screener_has_no_notice_metric_or_factor() -> None:
    keys = [m["key"] for m in screener_meta_metrics()]
    for factor in screener_meta_factors():
        keys.append(factor["key"])
        keys.extend(item["key"] for item in factor["inputs"])
    assert keys
    assert not [k for k in keys if re.search(r"regulator|notice|fsc|penalt|ruling|announce", k)]


# --- structure: which code may know the regulator layer -------------------------------------------

SRC = Path(quant_signal.__file__).parent
# Files that legitimately mention the regulator layer: its own modules, the worker that polls
# it, the route registration, the repository mixins, the shared poll plumbing, and the media
# files that exclude its feed states.
ALLOWED = {
    "adapters/rest/main.py",
    "application/feed_poll.py",
    "application/news_feeds.py",
    "application/news_media.py",
    "infrastructure/db/news_media_repository.py",
    "infrastructure/db/repository.py",
    "infrastructure/memory.py",
    "infrastructure/memory_news_media.py",
    "infrastructure/providers/news.py",
    "settings.py",
    "workers/news.py",
    # The data-health page reports whether the feeds were reached (requests, blocks): the
    # collector's status, never a notice's content.
    "adapters/rest/data_health.py",
    "application/data_health.py",
    "application/data_health_catalogue.py",
}
# Modules that decide what an AI sees, what a score counts or what a screen ranks by.
SEALED = [
    "application/llm_analysis.py",
    "application/official_evidence.py",
    "application/news_sync.py",
    "application/news_job.py",
    "application/news_media_queries.py",
    "application/opinion_window.py",
    "application/services.py",
    "application/screener.py",
    "application/market_rankings.py",
    "application/paper_proposals.py",
    "application/advice_recorder.py",
    "application/social_queries.py",
    "adapters/mcp/server.py",
    "infrastructure/memory_factors.py",
    "infrastructure/db/factor_repository.py",
    "quant/media_attention.py",
    "quant/news_sentiment.py",
    "quant/screener.py",
]


def _mentions(path: Path) -> bool:
    return bool(re.search(r"regulator", path.read_text(encoding="utf-8"), re.IGNORECASE))


def test_only_the_regulator_modules_and_their_wiring_know_the_layer() -> None:
    names = {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if _mentions(path) and "regulator" not in path.name
    }
    assert names <= ALLOWED, sorted(names - ALLOWED)


@pytest.mark.parametrize("module", SEALED)
def test_the_sealed_modules_never_mention_the_regulator_layer(module: str) -> None:
    path = SRC / module
    assert path.exists(), module
    assert not _mentions(path)
