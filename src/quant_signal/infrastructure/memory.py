from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from quant_signal.domain.models import (
    ApiKey,
    BacktestJob,
    BacktestReport,
    BacktestSpec,
    Bar,
    BrokerBranchFlow,
    ChipFlowSnapshot,
    DataSeriesStatus,
    DataStatus,
    FetchCoverage,
    InstitutionalFlow,
    Instrument,
    IntradaySnapshot,
    JobStatus,
    MarketDataStatus,
    MarketDataVersion,
    MarketEnvironmentSnapshot,
    MarketFlowDay,
    MarketIndustry,
    MarketObservation,
    MarketRankingRow,
    MarketStockDay,
    NewsItem,
    SignalSnapshot,
    SyncJob,
    SyncJobKind,
    User,
    hide_late_label,
    taipei_day_end,
)
from quant_signal.domain.ranking import finalize_ranking_value, ranking_raw_value
from quant_signal.infrastructure.column_limits import enforce_column_limits
from quant_signal.infrastructure.db.models import FetchCoverageRow
from quant_signal.infrastructure.db.prices import LatestQuote, MinuteBar
from quant_signal.infrastructure.memory_advice import MemoryAdviceMixin
from quant_signal.infrastructure.memory_derivatives import MemoryDerivativesMixin
from quant_signal.infrastructure.memory_etf import MemoryEtfMixin
from quant_signal.infrastructure.memory_factor_study import MemoryFactorStudyMixin
from quant_signal.infrastructure.memory_factors import MemoryFactorDataMixin
from quant_signal.infrastructure.memory_feed_stats import MemoryFeedStatsMixin
from quant_signal.infrastructure.memory_fundamentals import MemoryFundamentalsMixin
from quant_signal.infrastructure.memory_holders import MemoryHoldersMixin
from quant_signal.infrastructure.memory_index import MemoryIndexMixin
from quant_signal.infrastructure.memory_international import MemoryInternationalMixin
from quant_signal.infrastructure.memory_news_media import MemoryNewsMediaMixin
from quant_signal.infrastructure.memory_official import MemoryOfficialDataMixin
from quant_signal.infrastructure.memory_paper import MemoryPaperMixin
from quant_signal.infrastructure.memory_paper_actions import MemoryPaperActionsMixin
from quant_signal.infrastructure.memory_paper_proposals import MemoryPaperProposalMixin
from quant_signal.infrastructure.memory_paper_transfers import MemoryPaperTransferMixin
from quant_signal.infrastructure.memory_playbook import MemoryPlaybookMixin
from quant_signal.infrastructure.memory_regulator import MemoryRegulatorMixin
from quant_signal.infrastructure.memory_sector_flow import MemorySectorFlowMixin
from quant_signal.infrastructure.memory_short_data import MemoryShortDataMixin
from quant_signal.infrastructure.memory_social import MemorySocialMixin
from quant_signal.infrastructure.memory_strategy_lab import MemoryStrategyLabMixin
from quant_signal.infrastructure.memory_timeline import MemoryTimelineMixin


class MemoryQuantRepository(
    MemoryOfficialDataMixin,
    MemoryFactorDataMixin,
    MemoryFeedStatsMixin,
    MemoryHoldersMixin,
    MemoryShortDataMixin,
    MemoryFundamentalsMixin,
    MemoryDerivativesMixin,
    MemoryPaperMixin,
    MemoryPaperActionsMixin,
    MemoryPaperProposalMixin,
    MemoryPaperTransferMixin,
    MemoryEtfMixin,
    MemoryInternationalMixin,
    MemoryNewsMediaMixin,
    MemoryTimelineMixin,
    MemorySocialMixin,
    MemoryAdviceMixin,
    MemoryRegulatorMixin,
    MemoryFactorStudyMixin,
    MemoryStrategyLabMixin,
    MemorySectorFlowMixin,
    MemoryIndexMixin,
    MemoryPlaybookMixin,
):
    """Test and demo repository with the same contract as PostgreSQL."""

    def __init__(self) -> None:
        self.bars: dict[str, list[Bar]] = {}
        self.signals: list[SignalSnapshot] = []
        self.market_observations: dict[str, list[MarketObservation]] = {}
        self.market_environments: list[MarketEnvironmentSnapshot] = []
        self.institutional_flows: dict[str, list[InstitutionalFlow]] = {}
        self.branch_flows: dict[str, list[BrokerBranchFlow]] = {}
        self.chip_flows: list[ChipFlowSnapshot] = []
        self.jobs: dict[UUID, BacktestJob] = {}
        self.api_keys: dict[UUID, ApiKey] = {}
        self._api_key_hashes: dict[UUID, str] = {}
        self.instruments: dict[str, Instrument] = {}
        self.news_items: dict[str, list[NewsItem]] = {}
        self.fetch_coverage: dict[tuple[str, str, str, str], FetchCoverage] = {}
        self.sync_jobs: dict[UUID, SyncJob] = {}
        self.index_closes: dict = {}
        self.corporate_action_reports: dict[tuple[str, int], dict[str, Any]] = {}
        self.market_stock_days: dict[tuple[str, date, str], MarketStockDay] = {}
        self.market_industries: dict[str, MarketIndustry] = {}
        self.intraday_snapshots: dict[tuple[str, datetime], IntradaySnapshot] = {}
        # Bumped by every whole-market write; the data version the result caches key on.
        self._market_rev = 0
        self._newest_cache: tuple[int, date | None, datetime | None] = (-1, None, None)
        self.cache_namespace = f"mem:{uuid4()}"
        # Test seams for the ingest-owned price layers (``quote_latest``, ``minute_bars``).
        self.quotes_latest: dict[str, LatestQuote] = {}
        self.minute_bars: dict[str, list[MinuteBar]] = {}
        self.users: dict[UUID, User] = {}
        self.user_sessions: dict[str, tuple[UUID, datetime]] = {}
        self.usage: dict[tuple[UUID, str, date], int] = {}
        self.watchlists: dict[UUID, dict[str, tuple[str, str, datetime]]] = {}

    async def get_data_status(self) -> DataStatus:
        bar_series: list[DataSeriesStatus] = []
        for symbol, bars in self.bars.items():
            sources = sorted({bar.source for bar in bars})
            for source in sources:
                subset = [bar for bar in bars if bar.source == source]
                bar_series.append(
                    DataSeriesStatus(
                        key=symbol,
                        source=source,
                        first_date=min(bar.trading_date for bar in subset),
                        latest_date=max(bar.trading_date for bar in subset),
                        observations=len(subset),
                        adjusted_observations=sum(bar.adjusted_close is not None for bar in subset),
                        is_real=source != "synthetic_demo",
                    )
                )
        market_series: list[DataSeriesStatus] = []
        for market, observations in self.market_observations.items():
            sources = sorted({item.source for item in observations})
            for source in sources:
                subset = [item for item in observations if item.source == source]
                market_series.append(
                    DataSeriesStatus(
                        key=market,
                        source=source,
                        first_date=min(item.trading_date for item in subset),
                        latest_date=max(item.trading_date for item in subset),
                        observations=len(subset),
                        is_real=source != "synthetic_demo",
                    )
                )
        return DataStatus(
            generated_at=datetime.now(UTC),
            real_data_ready=any(item.is_real and item.observations >= 60 for item in bar_series),
            bar_series=bar_series,
            market_series=market_series,
            institutional_series=self._series_status(self.institutional_flows),
            branch_series=self._series_status(self.branch_flows),
        )

    async def upsert_bars(
        self,
        bars: list[Bar],
        *,
        instrument_name: str | None = None,
        market: str | None = None,
    ) -> int:
        if bars and (instrument_name is not None or market is not None):
            symbol = bars[0].symbol.upper()
            existing = self.instruments.get(symbol)
            self.instruments[symbol] = Instrument(
                symbol=symbol,
                name=instrument_name
                if instrument_name is not None
                else (existing.name if existing else None),
                market=market if market is not None else (existing.market if existing else None),
            )
        for bar in bars:
            symbol_bars = self.bars.setdefault(bar.symbol.upper(), [])
            symbol_bars = [
                existing
                for existing in symbol_bars
                if not (
                    existing.trading_date == bar.trading_date
                    and existing.source == bar.source
                    and existing.revision == bar.revision
                )
            ]
            symbol_bars.append(bar)
            self.bars[bar.symbol.upper()] = symbol_bars
        return len(bars)

    async def list_bars(
        self,
        symbol: str,
        *,
        end: date | None = None,
        start: date | None = None,
    ) -> list[Bar]:
        result = self.bars.get(symbol.upper(), [])
        if start:
            result = [bar for bar in result if bar.trading_date >= start]
        if end:
            result = [bar for bar in result if bar.trading_date <= end]
        return sorted(result, key=lambda bar: bar.trading_date)

    async def save_signal(self, snapshot: SignalSnapshot) -> None:
        self.signals.append(snapshot)

    async def upsert_institutional_flows(
        self,
        flows: list[InstitutionalFlow],
    ) -> int:
        for item in flows:
            existing = self.institutional_flows.setdefault(item.symbol.upper(), [])
            kept: list[InstitutionalFlow] = []
            for row in existing:
                if (row.trading_date, row.source, row.revision) == (
                    item.trading_date,
                    item.source,
                    item.revision,
                ):
                    # A row without a holding ratio never erases a stored one.
                    if item.foreign_holding_ratio is None and row.foreign_holding_ratio is not None:
                        item = item.model_copy(
                            update={"foreign_holding_ratio": row.foreign_holding_ratio}
                        )
                else:
                    kept.append(row)
            self.institutional_flows[item.symbol.upper()] = [*kept, item]
        return len(flows)

    async def list_institutional_flows(
        self,
        symbol: str,
        *,
        end: date | None = None,
        start: date | None = None,
    ) -> list[InstitutionalFlow]:
        result = self.institutional_flows.get(symbol.upper(), [])
        if start:
            result = [item for item in result if item.trading_date >= start]
        if end:
            result = [item for item in result if item.trading_date <= end]
        return sorted(result, key=lambda item: item.trading_date)

    async def upsert_broker_branch_flows(
        self,
        flows: list[BrokerBranchFlow],
    ) -> int:
        for item in flows:
            existing = self.branch_flows.setdefault(item.symbol.upper(), [])
            existing = [
                row
                for row in existing
                if not (
                    row.trading_date == item.trading_date
                    and row.branch_code == item.branch_code
                    and row.source == item.source
                    and row.revision == item.revision
                )
            ]
            self.branch_flows[item.symbol.upper()] = [*existing, item]
        return len(flows)

    async def list_broker_branch_flows(
        self,
        symbol: str,
        *,
        end: date | None = None,
        start: date | None = None,
    ) -> list[BrokerBranchFlow]:
        result = self.branch_flows.get(symbol.upper(), [])
        if start:
            result = [item for item in result if item.trading_date >= start]
        if end:
            result = [item for item in result if item.trading_date <= end]
        return sorted(result, key=lambda item: (item.trading_date, item.branch_code))

    async def save_chip_flow(self, snapshot: ChipFlowSnapshot) -> None:
        self.chip_flows.append(snapshot)

    async def upsert_market_observations(
        self,
        observations: list[MarketObservation],
    ) -> int:
        for observation in observations:
            market_items = self.market_observations.setdefault(
                observation.market.upper(),
                [],
            )
            market_items = [
                existing
                for existing in market_items
                if not (
                    existing.trading_date == observation.trading_date
                    and existing.source == observation.source
                    and existing.revision == observation.revision
                )
            ]
            market_items.append(observation)
            self.market_observations[observation.market.upper()] = market_items
        return len(observations)

    async def list_market_observations(
        self,
        market: str,
        *,
        end: date | None = None,
        start: date | None = None,
    ) -> list[MarketObservation]:
        result = self.market_observations.get(market.upper(), [])
        if start:
            result = [item for item in result if item.trading_date >= start]
        if end:
            result = [item for item in result if item.trading_date <= end]
        return sorted(result, key=lambda item: item.trading_date)

    async def save_market_environment(
        self,
        snapshot: MarketEnvironmentSnapshot,
    ) -> None:
        self.market_environments.append(snapshot)

    async def create_backtest_job(self, spec: BacktestSpec) -> BacktestJob:
        job = BacktestJob(
            id=uuid4(),
            status=JobStatus.QUEUED,
            spec=spec,
            created_at=datetime.now(UTC),
        )
        self.jobs[job.id] = job
        return job

    async def get_backtest_job(self, job_id: UUID) -> BacktestJob | None:
        return self.jobs.get(job_id)

    async def claim_next_backtest_job(self) -> BacktestJob | None:
        queued = next(
            (job for job in self.jobs.values() if job.status == JobStatus.QUEUED),
            None,
        )
        if not queued:
            return None
        updated = queued.model_copy(
            update={
                "status": JobStatus.RUNNING,
                "started_at": datetime.now(UTC),
            }
        )
        self.jobs[updated.id] = updated
        return updated

    async def complete_backtest_job(
        self,
        job_id: UUID,
        report: BacktestReport,
    ) -> None:
        current = self.jobs[job_id]
        self.jobs[job_id] = current.model_copy(
            update={
                "status": JobStatus.COMPLETED,
                "result": report,
                "completed_at": datetime.now(UTC),
            }
        )

    async def fail_backtest_job(self, job_id: UUID, error: str) -> None:
        current = self.jobs[job_id]
        self.jobs[job_id] = current.model_copy(
            update={
                "status": JobStatus.FAILED,
                "error": error,
                "completed_at": datetime.now(UTC),
            }
        )

    async def create_api_key(
        self,
        *,
        name: str,
        key_hash: str,
        key_prefix: str,
    ) -> ApiKey:
        key = ApiKey(
            id=uuid4(),
            name=name,
            key_prefix=key_prefix,
            created_at=datetime.now(UTC),
        )
        self._api_key_hashes[key.id] = key_hash
        self.api_keys[key.id] = key
        return key

    async def get_api_key_by_hash(self, key_hash: str) -> ApiKey | None:
        for key_id, stored_hash in self._api_key_hashes.items():
            if stored_hash == key_hash:
                return self.api_keys.get(key_id)
        return None

    async def list_api_keys(self) -> list[ApiKey]:
        return sorted(self.api_keys.values(), key=lambda key: key.created_at, reverse=True)

    async def revoke_api_key(self, key_id: UUID) -> bool:
        key = self.api_keys.get(key_id)
        if key is None or key.revoked_at is not None:
            return False
        self.api_keys[key_id] = key.model_copy(update={"revoked_at": datetime.now(UTC)})
        return True

    async def touch_api_key_last_used(self, key_id: UUID) -> None:
        key = self.api_keys.get(key_id)
        if key is None:
            return
        self.api_keys[key_id] = key.model_copy(update={"last_used_at": datetime.now(UTC)})

    async def search_instruments(
        self,
        query: str,
        *,
        limit: int = 10,
    ) -> list[Instrument]:
        normalized = query.strip()
        if not normalized:
            return []
        needle = normalized.upper()

        def rank(instrument: Instrument) -> tuple[int, str] | None:
            symbol = instrument.symbol.upper()
            name = instrument.name or ""
            if needle not in symbol and normalized not in name:
                return None
            if symbol == needle:
                score = 0
            elif symbol.startswith(needle):
                score = 1
            elif name == normalized:
                score = 2
            elif name.startswith(normalized):
                score = 3
            else:
                score = 4
            return (score, symbol)

        scored = [(rank(instrument), instrument) for instrument in self.instruments.values()]
        matches = sorted(
            (item for item in scored if item[0] is not None),
            key=lambda item: item[0],
        )
        return [instrument for _, instrument in matches[:limit]]

    async def list_news_items(
        self,
        symbol: str,
        *,
        end: date | None = None,
        start: date | None = None,
    ) -> list[NewsItem]:
        result = self.news_items.get(symbol.upper(), [])
        if start:
            start_dt = datetime.combine(start, datetime.min.time(), ZoneInfo("Asia/Taipei"))
            result = [item for item in result if item.published_at >= start_dt]
        if end:
            cutoff = taipei_day_end(end)
            result = [
                item
                for item in result
                if item.published_at < cutoff and (item.available_at or item.retrieved_at) < cutoff
            ]
        if end:
            result = [hide_late_label(item, taipei_day_end(end)) for item in result]
        return sorted(result, key=lambda item: item.published_at, reverse=True)

    async def upsert_news_items(self, items: list[NewsItem]) -> int:
        if items and items[0].symbol.upper() not in self.instruments:
            return 0
        for item in items:
            existing = self.news_items.setdefault(item.symbol.upper(), [])
            previous = next(
                (
                    row
                    for row in existing
                    if row.url == item.url
                    and row.source == item.source
                    and row.revision == item.revision
                ),
                None,
            )
            if previous is not None:
                update = {
                    "available_at": previous.available_at,
                    "retrieved_at": previous.retrieved_at,
                }
                if item.sentiment_label is None:
                    update.update(
                        sentiment_label=previous.sentiment_label,
                        sentiment_score=previous.sentiment_score,
                        classified_at=previous.classified_at,
                    )
                item = item.model_copy(update=update)
            existing = [row for row in existing if row is not previous]
            self.news_items[item.symbol.upper()] = [*existing, item]
        return len(items)

    async def instrument_exists(self, symbol: str) -> bool:
        return symbol.upper() in self.instruments

    async def list_watchlist_symbols(self) -> list[str]:
        return sorted({symbol for items in self.watchlists.values() for symbol in items})

    @staticmethod
    def _series_status(
        records: dict[str, list[InstitutionalFlow] | list[BrokerBranchFlow]],
    ) -> list[DataSeriesStatus]:
        result: list[DataSeriesStatus] = []
        for symbol, items in records.items():
            for source in sorted({item.source for item in items}):
                subset = [item for item in items if item.source == source]
                result.append(
                    DataSeriesStatus(
                        key=symbol,
                        source=source,
                        first_date=min(item.trading_date for item in subset),
                        latest_date=max(item.trading_date for item in subset),
                        observations=len(subset),
                        is_real=source != "synthetic_demo",
                    )
                )
        return result

    async def list_fetch_coverage(
        self,
        source: str,
        dataset: str,
        symbol: str,
        periods: list[str],
    ) -> dict[str, FetchCoverage]:
        found: dict[str, FetchCoverage] = {}
        for period in periods:
            entry = self.fetch_coverage.get((source, dataset, symbol.upper(), period))
            if entry is not None:
                found[period] = entry
        return found

    async def record_fetch_coverage(self, entries: list[FetchCoverage]) -> None:
        for entry in entries:
            enforce_column_limits(
                FetchCoverageRow, {**entry.model_dump(), "symbol": entry.symbol.upper()}
            )
            key = (entry.source, entry.dataset, entry.symbol.upper(), entry.period)
            self.fetch_coverage[key] = entry

    async def load_corporate_action_report(
        self, source: str, year: int
    ) -> dict[str, Any] | None:
        return self.corporate_action_reports.get((source, year))

    async def save_corporate_action_report(
        self, source: str, year: int, payload: dict[str, Any]
    ) -> None:
        self.corporate_action_reports.setdefault((source, year), payload)

    async def fetch_coverage_totals(
        self, feeds: list[tuple[str, str]], symbol: str = "*"
    ) -> dict[str, tuple[int, datetime | None]]:
        totals: dict[str, tuple[int, datetime | None]] = {}
        for source, dataset in feeds:
            entries = [
                entry
                for (entry_source, entry_dataset, of, _), entry in self.fetch_coverage.items()
                if entry_source == source and entry_dataset == dataset and of == symbol
            ]
            totals[dataset] = (
                sum(entry.status == "ok" for entry in entries),
                max((entry.fetched_at for entry in entries), default=None),
            )
        return totals

    async def enqueue_sync_job(
        self,
        kind: SyncJobKind,
        symbol: str,
        *,
        lookback_days: int = 500,
    ) -> tuple[SyncJob, bool]:
        normalized = symbol.upper()
        for job in self.sync_jobs.values():
            if (
                job.kind == kind
                and job.symbol == normalized
                and job.status in (JobStatus.QUEUED, JobStatus.RUNNING)
            ):
                return job, False
        job = SyncJob(
            id=uuid4(),
            kind=kind,
            symbol=normalized,
            status=JobStatus.QUEUED,
            lookback_days=lookback_days,
            created_at=datetime.now(UTC),
        )
        self.sync_jobs[job.id] = job
        return job, True

    async def claim_next_sync_job(self) -> SyncJob | None:
        queued = sorted(
            (job for job in self.sync_jobs.values() if job.status == JobStatus.QUEUED),
            # Institutions flows only run when nothing else is queued (see the Postgres twin).
            key=lambda job: (job.kind == SyncJobKind.INSTITUTIONS, job.created_at),
        )
        if not queued:
            return None
        claimed = queued[0].model_copy(
            update={
                "status": JobStatus.RUNNING,
                "started_at": datetime.now(UTC),
                "attempts": queued[0].attempts + 1,
            }
        )
        self.sync_jobs[claimed.id] = claimed
        return claimed

    async def has_queued_sync_jobs(self) -> bool:
        return any(job.status == JobStatus.QUEUED for job in self.sync_jobs.values())

    async def complete_sync_job(self, job_id: UUID) -> None:
        self.sync_jobs[job_id] = self.sync_jobs[job_id].model_copy(
            update={
                "status": JobStatus.COMPLETED,
                "error": None,
                "completed_at": datetime.now(UTC),
            }
        )

    async def fail_sync_job(self, job_id: UUID, error: str, *, retry: bool) -> None:
        update: dict = {"error": error[:4000]}
        if retry:
            update["status"] = JobStatus.QUEUED
        else:
            update["status"] = JobStatus.FAILED
            update["completed_at"] = datetime.now(UTC)
        self.sync_jobs[job_id] = self.sync_jobs[job_id].model_copy(update=update)

    async def release_sync_job(self, job_id: UUID) -> bool:
        job = self.sync_jobs.get(job_id)
        if job is None or job.status != JobStatus.RUNNING:
            return False
        self.sync_jobs[job_id] = job.model_copy(
            update={
                "status": JobStatus.QUEUED,
                "started_at": None,
                "attempts": max(job.attempts - 1, 0),
            }
        )
        return True

    async def requeue_stale_sync_jobs(self, *, older_than_seconds: float) -> int:
        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        count = 0
        for job_id, job in list(self.sync_jobs.items()):
            if (
                job.status == JobStatus.RUNNING
                and job.started_at is not None
                and job.started_at < cutoff
            ):
                self.sync_jobs[job_id] = job.model_copy(update={"status": JobStatus.QUEUED})
                count += 1
        return count

    async def list_tracked_symbols(self) -> list[str]:
        return sorted(
            symbol
            for symbol, instrument in self.instruments.items()
            if instrument.market in ("TW", "TWO")
        )

    async def upsert_market_stock_days(self, rows: list[MarketStockDay]) -> int:
        for item in rows:
            self.market_stock_days[(item.symbol, item.trading_date, item.source)] = item
        self._market_rev += 1
        return len(rows)

    async def upsert_market_industries(self, rows: list[MarketIndustry]) -> int:
        for item in rows:
            self.market_industries[item.symbol] = item
        self._market_rev += 1
        return len(rows)

    async def list_market_industries(self) -> list[MarketIndustry]:
        return list(self.market_industries.values())

    async def latest_quotes(self, symbols: list[str]) -> dict[str, LatestQuote]:
        wanted = {s.upper() for s in symbols}
        return {s: q for s, q in self.quotes_latest.items() if s in wanted}

    async def list_minute_bars(
        self, symbol: str, *, since: datetime, until: datetime
    ) -> list[MinuteBar]:
        return [
            bar for bar in self.minute_bars.get(symbol.upper(), []) if since <= bar.minute < until
        ]

    async def upsert_intraday_snapshots(self, rows: list[IntradaySnapshot]) -> int:
        """Test seam: production rows come from ``quote_latest`` (ingest service)."""
        for item in rows:
            self.intraday_snapshots[(item.symbol, item.taken_at)] = item
        self._market_rev += 1
        return len(rows)

    async def latest_intraday_snapshots(
        self, *, day: date, now: datetime
    ) -> list[IntradaySnapshot]:
        zone = ZoneInfo("Asia/Taipei")
        start = datetime.combine(day, time.min, zone)
        end = start + timedelta(days=1)
        latest: dict[str, IntradaySnapshot] = {}
        for item in self.intraday_snapshots.values():
            if not (start <= item.taken_at < end) or item.taken_at > now:
                continue
            if item.available_at > now:
                continue
            current = latest.get(item.symbol)
            if current is None or item.taken_at > current.taken_at:
                latest[item.symbol] = item
        return list(latest.values())

    def _market_rows(self, market: str | None, as_of: date | None) -> list[MarketStockDay]:
        cutoff = datetime.combine(as_of, time.max, ZoneInfo("Asia/Taipei")) if as_of else None
        return [
            item
            for item in list(self.market_stock_days.values())
            if (not market or market == "ALL" or item.market == market)
            and (as_of is None or item.trading_date <= as_of)
            and (cutoff is None or item.available_at <= cutoff)
        ]

    async def list_market_trading_dates(
        self,
        market: str | None,
        *,
        as_of: date | None,
        limit: int,
        require: str | None = None,
    ) -> list[date]:
        def compute() -> list[date]:
            by_day: dict[date, list[MarketStockDay]] = {}
            for item in self._market_rows(market, as_of):
                by_day.setdefault(item.trading_date, []).append(item)
            if require is not None:
                by_day = {
                    day: group
                    for day, group in by_day.items()
                    if self._all_markets_reported(group, require)
                }
            return sorted(by_day, reverse=True)[:limit]

        # A scan of the whole table: off the loop, as the database would be.
        return await asyncio.to_thread(compute)

    @staticmethod
    def _all_markets_reported(group: list[MarketStockDay], attr: str) -> bool:
        """A session counts once every market present that day has published it."""
        markets = {item.market for item in group}
        reported = {item.market for item in group if getattr(item, attr) is not None}
        return markets == reported

    async def list_market_stock_days(
        self, dates: list[date], market: str | None, *, as_of: date | None = None
    ) -> list[MarketStockDay]:
        wanted = set(dates)
        return [i for i in self._market_rows(market, as_of) if i.trading_date in wanted]

    async def market_flow_totals(
        self, dates: list[date], market: str | None, *, as_of: date | None = None
    ) -> list[MarketFlowDay]:
        rows = await self.list_market_stock_days(dates, market, as_of=as_of)
        result: list[MarketFlowDay] = []
        for day in sorted(set(dates)):
            group = [r for r in rows if r.trading_date == day]

            def net(attr: str, group: list[MarketStockDay] = group) -> list[tuple[int, float]]:
                return [(getattr(r, attr) or 0, r.close) for r in group]

            result.append(
                MarketFlowDay(
                    trading_date=day,
                    foreign_net_value=sum(n * c for n, c in net("foreign_net")),
                    trust_net_value=sum(n * c for n, c in net("trust_net")),
                    dealer_net_value=sum(n * c for n, c in net("dealer_net")),
                    foreign_net_shares=sum(n for n, _ in net("foreign_net")),
                    trust_net_shares=sum(n for n, _ in net("trust_net")),
                    dealer_net_shares=sum(n for n, _ in net("dealer_net")),
                    turnover_value=sum(r.turnover_value for r in group),
                    margin_balance=sum(r.margin_balance or 0 for r in group),
                    short_balance=sum(r.short_balance or 0 for r in group),
                    advancing=sum(r.change > 0 for r in group),
                    declining=sum(r.change < 0 for r in group),
                    unchanged=sum(r.change == 0 for r in group),
                    institutional_reported=self._all_markets_reported(group, "total_net"),
                    credit_reported=self._all_markets_reported(group, "margin_balance"),
                )
            )
        return result

    async def market_ranking(
        self,
        metric: str,
        dates: list[date],
        market: str | None,
        *,
        as_of: date | None,
        order: Literal["desc", "asc"],
        limit: int,
    ) -> list[MarketRankingRow]:
        if not dates:
            return []
        wanted = set(dates)
        latest = max(dates)
        by_symbol: dict[str, list[MarketStockDay]] = {}
        for item in self._market_rows(market, as_of):
            if item.trading_date in wanted:
                by_symbol.setdefault(item.symbol, []).append(item)
        scored: list[tuple[float | int, MarketStockDay]] = []
        for history in by_symbol.values():
            history.sort(key=lambda item: item.trading_date)
            if history[-1].trading_date != latest:
                continue
            raw = ranking_raw_value(metric, history)
            if raw is not None:
                scored.append((raw, history[-1]))
        # Ties break on symbol, ascending, whichever the direction.
        scored.sort(key=lambda pair: pair[1].symbol)
        scored.sort(key=lambda pair: pair[0], reverse=order == "desc")
        return [
            MarketRankingRow(
                symbol=newest.symbol,
                name=newest.name,
                market=newest.market,
                close=newest.close,
                change=newest.change,
                volume=newest.volume,
                turnover_value=newest.turnover_value,
                value=finalize_ranking_value(metric, raw),
            )
            for raw, newest in scored[:limit]
        ]

    async def list_market_sector_days(
        self, dates: list[date], *, as_of: date | None = None
    ) -> list[tuple[Any, ...]]:
        wanted = set(dates)
        rows = list(self.market_stock_days.values())
        cutoff = datetime.combine(as_of, time.max, ZoneInfo("Asia/Taipei")) if as_of else None

        def build() -> list[tuple[Any, ...]]:
            return [
                (
                    i.symbol,
                    i.trading_date,
                    i.name,
                    i.market,
                    i.close,
                    i.change,
                    i.volume,
                    i.turnover_value,
                    i.total_net,
                    i.available_at,
                )
                for i in rows
                if i.trading_date in wanted
                and (as_of is None or i.trading_date <= as_of)
                and (cutoff is None or i.available_at <= cutoff)
            ]

        return await asyncio.to_thread(build)

    async def market_data_version(self) -> MarketDataVersion:
        if self._newest_cache[0] != self._market_rev:
            newest = max((key[1] for key in self.market_stock_days), default=None)
            released = max(
                (
                    row.available_at
                    for key, row in self.market_stock_days.items()
                    if key[1] == newest
                ),
                default=None,
            )
            self._newest_cache = (self._market_rev, newest, released)
        return MarketDataVersion(
            newest_date=self._newest_cache[1],
            fingerprint=(
                self._market_rev,
                len(self.market_stock_days),
                len(self.market_industries),
                len(self.intraday_snapshots),
            ),
            newest_available_at=self._newest_cache[2],
        )

    async def market_session_summary(self, market: str) -> tuple[int, date | None]:
        days = {r.trading_date for r in self._market_rows(market, None)}
        return len(days), max(days, default=None)

    async def latest_market_observation_date(self, market: str, source: str) -> date | None:
        return max(
            (
                o.trading_date
                for o in self.market_observations.get(market.upper(), [])
                if o.source == source
            ),
            default=None,
        )

    async def market_data_status(self) -> list[MarketDataStatus]:
        result: list[MarketDataStatus] = []
        for market in ("TW", "TWO"):
            rows = self._market_rows(market, None)
            if not rows:
                continue
            dates = sorted({r.trading_date for r in rows})
            latest = [r for r in rows if r.trading_date == dates[-1]]
            result.append(
                MarketDataStatus(
                    market=market,  # type: ignore[arg-type]
                    first_date=dates[0],
                    last_date=dates[-1],
                    trading_days=len(dates),
                    stocks_on_last_day=len(latest),
                    institutional_coverage=sum(r.total_net is not None for r in latest)
                    / len(latest),
                    credit_coverage=sum(r.margin_balance is not None for r in latest) / len(latest),
                )
            )
        return result

    async def list_market_closes(
        self, dates: list[date], market: str
    ) -> list[tuple[str, date, float, float, int]]:
        wanted = set(dates)
        return [
            (r.symbol, r.trading_date, r.close, r.change, r.volume)
            for r in self.market_stock_days.values()
            if r.market == market and r.trading_date in wanted
        ]

    async def has_active_sync_job(self, kind: SyncJobKind) -> bool:
        return any(
            job.kind == kind and job.status in (JobStatus.QUEUED, JobStatus.RUNNING)
            for job in self.sync_jobs.values()
        )

    async def upsert_google_user(
        self,
        *,
        google_sub: str,
        email: str,
        name: str | None,
        picture: str | None,
    ) -> User:
        now = datetime.now(UTC)
        existing = next((u for u in self.users.values() if u.google_sub == google_sub), None)
        if existing:
            user = existing.model_copy(
                update={"email": email, "name": name, "picture": picture, "last_login_at": now}
            )
        else:
            user = User(
                id=uuid4(),
                google_sub=google_sub,
                email=email,
                name=name,
                picture=picture,
                created_at=now,
                last_login_at=now,
            )
        self.users[user.id] = user
        return user

    async def create_user_session(
        self, *, user_id: UUID, token_hash: str, expires_at: datetime
    ) -> None:
        self.user_sessions[token_hash] = (user_id, expires_at)

    async def get_user_by_session(self, token_hash: str, *, now: datetime) -> User | None:
        entry = self.user_sessions.get(token_hash)
        if entry is None or entry[1] <= now:
            return None
        user = self.users.get(entry[0])
        return user if user and user.is_active else None

    async def delete_user_session(self, token_hash: str) -> None:
        self.user_sessions.pop(token_hash, None)

    async def consume_usage(
        self, user_id: UUID, action: str, day: date, *, limit: int
    ) -> tuple[bool, int]:
        key = (user_id, action, day)
        count = self.usage.get(key, 0)
        if limit <= 0 or count >= limit:
            return False, count
        self.usage[key] = count + 1
        return True, count + 1

    async def list_active_sync_jobs(self, kind: SyncJobKind) -> list[SyncJob]:
        return [
            job
            for job in self.sync_jobs.values()
            if job.kind == kind and job.status in (JobStatus.QUEUED, JobStatus.RUNNING)
        ]

    async def search_market_stocks(self, query: str, *, limit: int = 10) -> list[Instrument]:
        needle = query.strip().lower()
        if not needle or not self.market_stock_days:
            return []
        latest = max(item.trading_date for item in self.market_stock_days.values())
        found = {
            item.symbol: Instrument(
                symbol=item.symbol, name=item.name, market=item.market, tracked=False
            )
            for item in self.market_stock_days.values()
            if item.trading_date == latest
            and (needle in item.symbol.lower() or needle in item.name.lower())
        }
        return list(found.values())[: max(limit, 1) * 5]

    async def list_market_stock_rows(
        self, symbols: list[str], dates: list[date]
    ) -> list[MarketStockDay]:
        wanted, days = {item.upper() for item in symbols}, set(dates)
        return [
            item
            for item in self.market_stock_days.values()
            if item.symbol in wanted and item.trading_date in days
        ]

    async def list_watchlist(self, user_id: UUID) -> list[tuple[str, str, str, datetime]]:
        items = self.watchlists.get(user_id, {})
        return sorted(
            ((symbol, name, market, added) for symbol, (name, market, added) in items.items()),
            key=lambda row: (row[3], row[0]),
        )

    async def add_watchlist_item(
        self, user_id: UUID, *, symbol: str, name: str, market: str, limit: int
    ) -> Literal["added", "exists", "full"]:
        items = self.watchlists.setdefault(user_id, {})
        if symbol in items:
            return "exists"
        if len(items) >= limit:
            return "full"
        items[symbol] = (name, market, datetime.now(UTC))
        return "added"

    async def remove_watchlist_item(self, user_id: UUID, symbol: str) -> bool:
        return self.watchlists.get(user_id, {}).pop(symbol, None) is not None
