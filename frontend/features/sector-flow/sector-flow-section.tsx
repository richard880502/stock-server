"use client";

import { useEffect, useRef, useState } from "react";
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { ClockIcon, InfoIcon } from "@/components/icons";
import { SegmentedControl } from "@/components/segmented-control";
import {
  FLOW_WEEK_OPTIONS,
  getSectorFlowDetail,
  getSectorFlows,
} from "@/lib/api/sector-flow";
import { shortDate } from "@/lib/format";
import { useMarketResource } from "../market/use-market-resource";
import { FLOW_METRICS, type FlowMetric } from "./sector-flow-model";
import { FlowDetailBody, FlowGrid, FlowLists } from "./sector-flow-parts";

const WEEK_OPTIONS = FLOW_WEEK_OPTIONS.map((value) => ({ value, label: `${value} 週` }));
const DETAIL_ID = "sector-flow-detail";

function Skeleton({ rows }: { rows: number }) {
  return (
    <div aria-hidden="true" className="board-skeleton">
      {Array.from({ length: rows }, (_, i) => (
        <span key={i} className="skeleton block" style={{ height: 40 }} />
      ))}
    </div>
  );
}

/** Where the money has been going, week by week (跨週族群資金流向). */
export function SectorFlowSection({ asOf }: { asOf: string }) {
  const [weeks, setWeeks] = useState<number>(12);
  const [metric, setMetric] = useState<FlowMetric>("net_share");
  const [picked, setSelected] = useState<string | null>(null);

  const overview = useMarketResource(`sector-flow|${weeks}|${asOf}`, (signal) =>
    getSectorFlows({ weeks, asOf }, { signal }),
  );
  // The group a reader had open can disappear (other week count or date): fall back to the overview.
  const selected =
    picked !== null && overview.data && !overview.data.groups.some((g) => g.code === picked)
      ? null
      : picked;
  const detail = useMarketResource(
    selected ? `sector-flow-detail|${selected}|${weeks}|${asOf}` : null,
    (signal) => getSectorFlowDetail({ code: selected ?? "", weeks, asOf }, { signal }),
  );

  const data = overview.data;
  const busy = overview.stale || overview.loading;
  const scrollPending = useRef(false);
  const pick = (code: string) => {
    scrollPending.current = code !== selected;
    setSelected((current) => (current === code ? null : code));
  };
  useEffect(() => {
    if (!selected || !scrollPending.current) return;
    scrollPending.current = false;
    const reduce = globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    document.getElementById(DETAIL_ID)?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }, [selected, detail.data]);

  const selectedName = data?.groups.find((group) => group.code === selected)?.name;
  const hasRows = !!data && data.groups.length > 0;

  return (
    <section className="sector-section flow-section" aria-label="跨週族群資金流向">
      <div className="view-heading sector-heading">
        <h2>跨週資金流向</h2>
        <p>
          資金慢慢往哪裡去：每個族群每週的法人（三大法人）買賣超、成交比重與漲跌，看出一天或一週的表格看不到的緩慢輪動；大戶持股變化則來自集保每週公布的持股分布。
        </p>
      </div>

      <Card
        title="族群資金流向熱力圖"
        sub={
          data?.data_through ? (
            <span className="chip plain num">資料至 {shortDate(data.data_through)}</span>
          ) : undefined
        }
        aside={
          <div className="flow-controls">
            <SegmentedControl label="顯示週數" value={weeks} options={WEEK_OPTIONS} onChange={setWeeks} />
            <SegmentedControl label="格內指標" value={metric} options={FLOW_METRICS} onChange={setMetric} wrap />
          </div>
        }
        className="sector-card"
      >
        {overview.error && !data && (
          <EmptyState icon={<InfoIcon size={22} />} title="暫時無法載入資金流向">
            {overview.error}
          </EmptyState>
        )}
        {!data && !overview.error && <Skeleton rows={8} />}
        {data && !hasRows && (
          <EmptyState
            icon={data.backfill_pending ? <ClockIcon size={22} /> : <InfoIcon size={22} />}
            title={data.backfill_pending ? "資料回補中" : "沒有可用的資金流向資料"}
          >
            {data.backfill_pending
              ? "歷史資料還在下載，完成後這裡會自動出現。"
              : !data.classification_ready
                ? "產業分類還在同步中（每週更新一次），完成後會出現族群資料。"
                : "這個日期沒有可分析的個股資料。"}
          </EmptyState>
        )}
        {data && hasRows && (
          <div className={busy ? "is-refreshing" : undefined} aria-busy={busy}>
            <FlowLists data={data} selected={selected} onSelect={pick} />
            <FlowGrid data={data} metric={metric} selected={selected} onSelect={pick} />
          </div>
        )}
      </Card>

      {selected && (
        <Card
          title={`${selectedName ?? detail.data?.group?.name ?? "族群"}逐週明細`}
          sub="三大法人買賣超（買賣股數 × 當日收盤價）、成交比重與期間內法人買賣超最多的個股"
          aside={
            <button type="button" className="button small" onClick={() => setSelected(null)}>
              收合
            </button>
          }
          id={DETAIL_ID}
          className="sector-card"
        >
          {detail.error && !detail.data && (
            <EmptyState icon={<InfoIcon size={22} />} title="暫時無法載入明細">
              請稍後再試，或收合後改選其他族群。
            </EmptyState>
          )}
          {!detail.data && !detail.error && <Skeleton rows={5} />}
          {detail.data && (
            <div className={detail.stale || detail.loading ? "is-refreshing" : undefined}>
              <FlowDetailBody detail={detail.data} />
            </div>
          )}
        </Card>
      )}
    </section>
  );
}
