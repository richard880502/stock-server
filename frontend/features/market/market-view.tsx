"use client";

import { useState } from "react";
import { BackfillProgress, BackfillProgressSkeleton } from "@/components/backfill-progress";
import { AsOfControl } from "@/components/as-of-control";
import { ErrorBanner } from "@/components/error-banner";
import { getMarketFlows, getMarketRankings } from "@/lib/api/endpoints";
import { needsAttention } from "@/lib/backfill";
import { useDashboard } from "@/lib/dashboard-context";
import { useBackfillStatus } from "@/lib/use-backfill-status";
import { DerivativesSection } from "./derivatives-section";
import { MarketDataFooter } from "./data-footer";
import { FlowSection } from "./flow-section";
import { MarketControls } from "./market-controls";
import { AwaitingReportNotice, BackfillNotice, PartialHistoryNotice } from "./market-notices";
import { METRICS } from "./metrics";
import { RankingBoard } from "./ranking-board";
import { SectorFlowSection } from "../sector-flow/sector-flow-section";
import { SectorSection } from "./sector-section";
import { OptionsTiltCard } from "./options-tilt-card";
import { TimingCard } from "./timing-card";
import { useCommittedAsOf } from "./use-committed-as-of";
import { useMarketParams } from "./use-market-params";
import { useMarketResource } from "./use-market-resource";

const LIMIT = 20;

export function MarketView() {
  const { query } = useDashboard();
  const { params, update } = useMarketParams();
  const asOf = useCommittedAsOf(query.asOf);
  const info = METRICS[params.metric];

  const rankingKey = (order: "desc" | "asc") =>
    `${order}|${params.metric}|${params.market}|${params.window}|${asOf}`;
  const loadRanking = (order: "desc" | "asc") => (signal: AbortSignal) =>
    getMarketRankings(
      { metric: params.metric, market: params.market, window: params.window, order, limit: LIMIT, asOf },
      { signal },
    );

  const top = useMarketResource(rankingKey("desc"), loadRanking("desc"));
  const bottom = useMarketResource(info.bottom ? rankingKey("asc") : null, loadRanking("asc"));

  const flows = useMarketResource(`flows|${params.market}|${params.range}|${asOf}`, (signal) =>
    getMarketFlows({ market: params.market, days: params.range, asOf }, { signal }),
  );

  const lead = top.data && top.data.metric === params.metric ? top.data : null;
  const backfill = Boolean(
    lead?.backfill_pending || bottom.data?.backfill_pending || flows.data?.backfill_pending,
  );
  const status = useBackfillStatus();
  const showProgress = status.rows !== null && status.rows.some(needsAttention);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const error = top.error ?? bottom.error ?? flows.error;
  const retry = () => {
    if (top.error) top.retry();
    if (bottom.error) bottom.retry();
    if (flows.error) flows.retry();
  };

  return (
    <>
      <div className="view-heading">
        <div className="view-heading-row">
          <h1>市場</h1>
          <AsOfControl />
        </div>
        <p>看資金流向哪裡：法人買賣超、成交與信用排行，再對照整體資金趨勢。</p>
      </div>

      <TimingCard />

      <OptionsTiltCard />

      <MarketControls
        market={params.market}
        window={params.window}
        metric={params.metric}
        onMarket={(market) => update({ market })}
        onWindow={(window) => update({ window })}
        onMetric={(metric) => update({ metric })}
      />

      {status.rows === null && !status.settled && status.slow ? (
        <BackfillProgressSkeleton />
      ) : showProgress ? (
        <BackfillProgress rows={status.rows ?? []} />
      ) : (
        // Status endpoint missing or failed, or it says "complete" while a list still reports
        // pending: keep the generic notice so the page never goes silent about missing data.
        backfill && <BackfillNotice />
      )}
      {error && error !== dismissed && (
        <ErrorBanner message={error} onDismiss={() => setDismissed(error)} onRetry={retry} />
      )}
      {lead?.awaiting_report_date && info.report && (
        <AwaitingReportNotice
          report={info.report}
          awaiting={lead.awaiting_report_date}
          through={lead.data_through}
        />
      )}
      {lead && lead.trading_days > 0 && lead.trading_days < params.window && (
        <PartialHistoryNotice days={lead.trading_days} window={params.window} />
      )}

      <div className="board-grid">
        <RankingBoard
          title={info.top}
          metric={params.metric}
          scope={params.market}
          window={params.window}
          data={top.data}
          loading={top.loading}
          stale={top.stale}
          failed={top.error !== null}
        />
        {info.bottom && (
          <RankingBoard
            title={info.bottom}
            metric={params.metric}
            scope={params.market}
            window={params.window}
            data={bottom.data}
            loading={bottom.loading}
            stale={bottom.stale}
            failed={bottom.error !== null}
            />
        )}
      </div>

      <FlowSection
        scope={params.market}
        range={params.range}
        cumulative={params.cumulative}
        onRange={(range) => update({ range })}
        onCumulative={(cumulative) => update({ cumulative })}
        data={flows.data}
        loading={flows.loading}
        stale={flows.stale}
      />

      <DerivativesSection asOf={asOf} />

      <SectorSection asOf={asOf} />

      <SectorFlowSection asOf={asOf} />

      <MarketDataFooter refreshKey={flows.data} />
    </>
  );
}
