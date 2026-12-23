"use client";

import { Card } from "@/components/card";
import { ChevronDownIcon } from "@/components/icons";
import { ResearchTable } from "@/components/research-table";
import { Stat, StatGrid } from "@/components/stat";
import { ToneChip } from "@/components/status-chip";
import { usePolled } from "@/features/paper/use-paper-data";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { getMarketTiming } from "@/lib/api/endpoints";
import type { MarketTiming, TimingPerformance } from "@/lib/api/types";
import { directionOf, formatNumber, formatSigned } from "@/lib/format";
import { conditionSentence, statusSentence, summarySentence } from "./timing-model";

const pct = (value: number | null) => (value === null ? "—" : `${formatSigned(value, 1)}%`);
const tone = (value: number | null) => (value === null ? "" : `text-${directionOf(value)}`);
const level = (value: number | null) => (value === null ? "—" : formatNumber(value, 0));

function Numbers({ timing }: { timing: MarketTiming }) {
  const { high, low } = timing;
  return (
    <StatGrid>
      <Stat label="加權指數收盤" value={level(timing.latest_close)} note={timing.as_of} />
      {timing.averages.map((average) => (
        <Stat
          key={average.window}
          label={`距 ${average.window} 日線`}
          value={pct(average.distance_pct)}
          valueClassName={tone(average.distance_pct)}
          note={average.value === null ? "資料不足" : `均線 ${level(average.value)}`}
        />
      ))}
      <Stat
        label="距 250 日高點"
        value={pct(high?.distance_pct ?? null)}
        valueClassName={tone(high?.distance_pct ?? null)}
        note={
          high && low
            ? `高 ${level(high.close)}（${high.date}）；區間低 ${level(low.close)}（${low.date}）`
            : "資料不足"
        }
      />
    </StatGrid>
  );
}

function Record({ timing }: { timing: MarketTiming }) {
  const { comparison, trips } = timing;
  const rows: [string, TimingPerformance][] = comparison
    ? [
        ["照季線規則做", comparison.rule],
        ["一直抱著", comparison.buy_and_hold],
      ]
    : [];
  return (
    <>
      <p className="note">{summarySentence(timing)}</p>
      {comparison && (
        <ResearchTable label="季線規則與一直抱著的比較" headers={["做法", "年化報酬", "最大回落", "持股時間"]}>
          {rows.map(([name, result]) => (
            <tr key={name}>
              <td>{name}</td>
              <td>{pct(result.annualized_pct)}</td>
              <td>{pct(result.max_drawdown_pct)}</td>
              <td>{formatNumber(result.in_market_pct, 0)}%</td>
            </tr>
          ))}
        </ResearchTable>
      )}
      {trips.length > 0 && (
        <details className="disclosure">
          <summary>
            <span>歷史紀錄（{trips.length} 次出場）</span>
            <ChevronDownIcon size={16} />
          </summary>
          <div className="disclosure-body">
            <ResearchTable
              label="每次出場與買回"
              headers={["出場日", "賣出點位", "買回日", "買回點位", "買回比賣出"]}
            >
              {[...trips].reverse().map((trip) => (
                <tr key={trip.exit_date}>
                  <td>{trip.exit_date}</td>
                  <td>{level(trip.exit_close)}</td>
                  <td>{trip.entry_date ?? "尚未買回"}</td>
                  <td>{level(trip.entry_close)}</td>
                  <td>
                    {trip.entry_date === null
                      ? `目前指數 ${pct(trip.open_diff_pct)}`
                      : pct(trip.diff_pct)}
                  </td>
                </tr>
              ))}
            </ResearchTable>
          </div>
        </details>
      )}
    </>
  );
}

export function TimingBody({ timing }: { timing: MarketTiming }) {
  if (timing.latest_close === null) {
    return <p className="note">指數歷史還在回補，收盤後更新。</p>;
  }
  return (
    <div style={{ display: "grid", gap: "var(--space-4)" }}>
      {timing.state === null ? (
        <p className="note">指數歷史資料不足，還不能判斷該在場內還是場外。</p>
      ) : (
        <div>
          <p>
            <ToneChip tone={timing.state === "holding" ? "flat" : "warn"}>
              {timing.state === "holding" ? "持股" : "空手"}
            </ToneChip>{" "}
            <strong>{statusSentence(timing)}</strong>
          </p>
          <p>{conditionSentence(timing)}</p>
          <p className="note">季線每天都會跟著變動。</p>
        </div>
      )}
      <Numbers timing={timing} />
      {timing.state !== null && <Record timing={timing} />}
      <p className="note">
        {`資料只含指數、不含股息；每次買賣扣 ${timing.cost_pct}% 成本，訊號確認後下一個交易日收盤執行。`}
        {"這是歷史統計，不是投資建議。"}
      </p>
    </div>
  );
}

export function TimingCard() {
  const resource = usePolled("market-timing", (signal) => getMarketTiming("TW", { signal }));
  return (
    <Card title="大盤進退場" sub="加權指數的季線規則">
      {resource.error ? (
        <CardError message={resource.error.message} onRetry={resource.reload} />
      ) : !resource.data ? (
        <CardSkeleton label="大盤進退場載入中" />
      ) : (
        <TimingBody timing={resource.data} />
      )}
    </Card>
  );
}
