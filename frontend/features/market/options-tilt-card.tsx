"use client";

import { Card } from "@/components/card";
import { ResearchTable } from "@/components/research-table";
import { Stat, StatGrid } from "@/components/stat";
import { ToneChip } from "@/components/status-chip";
import { usePolled } from "@/features/paper/use-paper-data";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { getOptionsTilt } from "@/lib/api/endpoints";
import type { OptionsTilt, OptionsTiltPerformance } from "@/lib/api/types";
import { directionOf, formatNumber, formatSigned } from "@/lib/format";
import {
  methodSentence,
  notReadySentence,
  stateName,
  stateSentence,
  trackingSentence,
} from "./options-tilt-model";

const pct = (value: number) => `${formatSigned(value, 1)}%`;
/** Thousand NT$ → 億. */
const yi = (thousands: number) => `${formatSigned(thousands / 100_000, 1)} 億元`;

function Numbers({ tilt }: { tilt: OptionsTilt }) {
  const { latest, switches_past_year: switches, index_close: close } = tilt;
  const z = latest?.z ?? null;
  return (
    <StatGrid>
      <Stat
        label="最新淨額"
        value={latest ? yi(latest.net_value_ntd_k) : "—"}
        note={tilt.as_of}
      />
      <Stat
        label="相對近一年平均"
        value={z === null ? "—" : `${formatSigned(z, 2)} 個標準差`}
        valueClassName={z === null ? "" : `text-${directionOf(z)}`}
      />
      <Stat label="近一年換邊" value={switches === null ? "—" : `${switches} 次`} />
      <Stat label="加權指數收盤" value={close === null ? "—" : formatNumber(close, 0)} />
    </StatGrid>
  );
}

/** z values of the last 250 sessions around zero, stretched to the card's width. */
function ZLine({ series }: { series: OptionsTilt["series"] }) {
  const values = series.slice(-250).map((point) => point.z);
  if (values.length < 2) return null;
  const width = 600;
  const height = 80;
  const pad = 2;
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const span = max - min || 1;
  const x = (i: number) => (i / (values.length - 1)) * width;
  const y = (v: number) => pad + (1 - (v - min) / span) * (height - pad * 2);
  return (
    <svg
      className="sparkline"
      width="100%"
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      style={{ color: "var(--accent)" }}
      role="img"
      aria-label="近一年的偏多偏空走勢"
    >
      <line className="sparkline-base" x1={0} x2={width} y1={y(0)} y2={y(0)} vectorEffect="non-scaling-stroke" />
      <polyline
        points={values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}
        fill="none"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

function Comparison({ comparison }: { comparison: NonNullable<OptionsTilt["comparison"]> }) {
  const rows: [string, OptionsTiltPerformance][] = [
    ["偏多才持股", comparison.rule],
    ["一直抱著", comparison.buy_and_hold],
  ];
  return (
    <>
      <p className="note">{`${comparison.start} 到 ${comparison.end} 的歷史回算，以加權指數計。`}</p>
      <ResearchTable label="照這個指標做與一直抱著的比較" headers={["做法", "年化報酬", "最大回落", "持股時間"]}>
        {rows.map(([name, result]) => (
          <tr key={name}>
            <td>{name}</td>
            <td>{pct(result.annualized_pct)}</td>
            <td>{pct(result.max_drawdown_pct)}</td>
            <td>{formatNumber(result.in_market_pct, 0)}%</td>
          </tr>
        ))}
      </ResearchTable>
    </>
  );
}

function Cautions() {
  return (
    <div>
      <p className="note">研究結果（2020–2026）：照這個指標做，下跌時少賠很多，但長期報酬沒有被證明贏過一直抱著。</p>
      <p className="note">低點後的反彈常常跟不上；它只有大約一半的時間持股。</p>
      <p className="note">有效的是金額，不是口數，所以它反映的比較像選擇權價格裡的恐慌程度，不一定是外資的看法。</p>
    </div>
  );
}

export function OptionsTiltBody({ tilt }: { tilt: OptionsTilt }) {
  const disclaimer = (
    <p className="note">
      {`資料只含指數、不含股息；每次換邊扣 ${tilt.cost_pct}% 成本，訊號出現後下一個交易日收盤執行。`}
      {"這是歷史統計，不是投資建議。"}
    </p>
  );
  if (!tilt.ready || tilt.state === null) {
    return (
      <div style={{ display: "grid", gap: "var(--space-4)" }}>
        <p className="note">{notReadySentence(tilt)}</p>
        {disclaimer}
      </div>
    );
  }
  return (
    <div style={{ display: "grid", gap: "var(--space-4)" }}>
      <div>
        <p>
          <ToneChip tone={tilt.state === "bullish" ? "flat" : "warn"}>{stateName(tilt.state)}</ToneChip>{" "}
          <strong>{stateSentence(tilt)}</strong>
        </p>
        <p>{methodSentence(tilt)}</p>
      </div>
      <Numbers tilt={tilt} />
      <ZLine series={tilt.series} />
      {tilt.comparison && <Comparison comparison={tilt.comparison} />}
      <p className="note">{trackingSentence(tilt)}</p>
      <Cautions />
      {disclaimer}
    </div>
  );
}

export function OptionsTiltCard() {
  const resource = usePolled("options-tilt", (signal) => getOptionsTilt({ signal }));
  return (
    <Card title="外資選擇權偏多或偏空" sub="追蹤中的指標，不影響本站的大盤規則">
      {resource.error ? (
        <CardError message={resource.error.message} onRetry={resource.reload} />
      ) : !resource.data ? (
        <CardSkeleton label="外資選擇權指標載入中" />
      ) : (
        <OptionsTiltBody tilt={resource.data} />
      )}
    </Card>
  );
}
