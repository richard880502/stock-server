"use client";

import { useMemo, useState } from "react";
import { Card } from "@/components/card";
import { ChartFrame, ChartLegend } from "@/components/charts/chart-frame";
import { linear, niceTicks, sampleIndices } from "@/components/charts/scale";
import { ErrorBanner } from "@/components/error-banner";
import { SegmentedControl } from "@/components/segmented-control";
import {
  type ClosedTrade,
  getPerformance,
  type PerformancePoint,
  type PerformanceReport,
  type PerformanceWindow,
  type TradeOrigin,
  type TradeStats,
} from "@/lib/api/paper-performance";
import { shortDate } from "@/lib/format";
import { toneClass } from "./paper-math";
import {
  barShares,
  bucketLabel,
  bucketSide,
  drawdownText,
  extremeLabels,
  factorText,
  moneyText,
  ORIGIN_LABEL,
  ORIGIN_NOTE,
  pctText,
  rateText,
  WINDOWS,
} from "./performance-math";
import { usePolled } from "./use-paper-data";
import "./performance.css";

const STRATEGY = "var(--series-strategy)";
const BASELINE = "var(--series-baseline)";

/** 績效報表 of one paper account: loads the report for the chosen window. */
export function PerformanceCard({
  accountId,
  refreshToken,
  readOnly = false,
}: {
  accountId: string;
  refreshToken: number;
  /** A site account: no comparison of who placed the orders. */
  readOnly?: boolean;
}) {
  const [window, setWindow] = useState<PerformanceWindow>("all");
  const report = usePolled(`perf|${accountId}|${window}|${refreshToken}`, (signal) =>
    getPerformance(accountId, window, { signal }),
  );
  const data = report.data && report.data.account_id === accountId ? report.data : null;
  return (
    <Card
      title="績效報表"
      sub={
        readOnly
          ? "用已經賣出的交易與每日權益，看站上規則的做法到底賺不賺錢"
          : "用已經賣出的交易與每日權益，看你和 AI 提案的做法到底賺不賺錢；入金／出金不算損益"
      }
      aside={<SegmentedControl label="報表區間" value={window} options={WINDOWS} onChange={setWindow} />}
      className="paper-performance"
    >
      {report.error && !data && (
        <ErrorBanner message={report.error.message} onDismiss={() => {}} onRetry={report.reload} />
      )}
      {!data && !report.error && <span className="skeleton block perf-skeleton" aria-label="載入中" />}
      {data && (
        <div className={report.stale || report.loading ? "is-refreshing" : undefined}>
          <PerformanceView report={data} readOnly={readOnly} />
        </div>
      )}
    </Card>
  );
}

/** Presentational body of the report: everything comes from `report`. */
export function PerformanceView({ report, readOnly = false }: { report: PerformanceReport; readOnly?: boolean }) {
  const { sample, returns, trades } = report;
  return (
    <div className="perf">
      {(!sample.enough_trades || !sample.enough_days) && (
        <p className="perf-thin" role="status">
          樣本還很小：已賣出 {sample.closed_trades} 筆交易（至少 {sample.min_trades} 筆）、{sample.equity_days} 個交易日的資料（至少{" "}
          {sample.min_days} 天）。下面的數字都是真實紀錄，但現在還不能拿來下結論。
        </p>
      )}
      {report.insights.length > 0 && (
        <ul className="perf-insights" aria-label="一句話看懂">
          {report.insights.map((item) => (
            <li key={item.code}>{item.text}</li>
          ))}
        </ul>
      )}

      <section aria-label="報酬與大盤比較">
        <h3 className="perf-heading">對照加權指數</h3>
        <div className="stat-grid">
          <Figure
            label="帳戶報酬"
            value={pctText(returns.account_return_pct)}
            tone={returns.account_return_pct}
            note={returns.base_date ? `時間加權，從 ${returns.base_date} 收盤算起；入金出金不算損益` : undefined}
          />
          <Figure
            label="同期帳戶報酬"
            value={pctText(returns.compared_account_return_pct)}
            tone={returns.compared_account_return_pct}
            note={returns.compared_through ? `與大盤比較的那一段：${comparedSpan(returns)}` : "沒有大盤資料可比"}
          />
          <Figure
            label="加權指數"
            value={pctText(returns.benchmark_return_pct)}
            tone={returns.benchmark_return_pct}
            note={returns.compared_through ? comparedSpan(returns) : undefined}
          />
          <Figure label="超額報酬" value={pctText(returns.excess_pct)} tone={returns.excess_pct} note="同期帳戶報酬減加權指數" />
          <Figure
            label="最大回撤（帳戶）"
            value={returns.account_drawdown ? pctText(returns.account_drawdown.depth_pct) : "—"}
            tone={returns.account_drawdown?.depth_pct}
            note={drawdownText(returns.account_drawdown)}
          />
          <Figure
            label="最大回撤（加權指數）"
            value={returns.benchmark_drawdown ? pctText(returns.benchmark_drawdown.depth_pct) : "—"}
            tone={returns.benchmark_drawdown?.depth_pct}
            note={drawdownText(returns.benchmark_drawdown)}
          />
        </div>
        {returns.benchmark_note && (
          <p className="note perf-note" role="status">
            {returns.benchmark_note}
          </p>
        )}
        <IndexChart points={report.points} />
      </section>

      <section aria-label="交易統計">
        <h3 className="perf-heading">已賣出的交易（{trades.count} 筆）</h3>
        <StatsGrid stats={trades} openPositions={sample.open_positions} />
        {trades.count > 0 && (
          <p className="note perf-note">
            一筆交易 ＝ 從買進到全部賣出的一個來回；損益已含手續費與證交稅，期間收到的現金股利也算進去。還抱著的 {sample.open_positions} 檔不在統計內。
          </p>
        )}
      </section>

      {trades.count > 0 && (
        <section aria-label="單筆損益分布">
          <h3 className="perf-heading">單筆損益分布（％）</h3>
          <Histogram buckets={report.histogram} />
        </section>
      )}

      {!readOnly && (
        <section aria-label="依來源">
          <h3 className="perf-heading">AI 提案 vs 自己下單</h3>
          <OriginTable report={report} />
        </section>
      )}

      {report.notes.length > 0 && (
        <ul className="perf-notes note" aria-label="計算方式">
          {report.notes.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      )}

      {report.recent_trades.length > 0 && (
        <section aria-label="最近賣出的交易">
          <h3 className="perf-heading">最近賣出的交易</h3>
          <TradesTable trades={report.recent_trades} />
        </section>
      )}
    </div>
  );
}

/** The period the account and the index are compared over, in words. */
function comparedSpan(returns: PerformanceReport["returns"]): string {
  const moved = returns.compared_from !== null && returns.compared_from !== returns.base_date;
  return moved
    ? `從 ${returns.compared_from} 收盤，到 ${returns.compared_through}`
    : `同一個起點，到 ${returns.compared_through}`;
}

function Figure({
  label,
  value,
  note,
  tone,
}: {
  label: string;
  value: string;
  note?: string;
  tone?: number | null;
}) {
  return (
    <div className="stat">
      <span className="stat-label">{label}</span>
      <strong className={`stat-value ${tone == null ? "" : toneClass(tone)}`.trim()}>{value}</strong>
      {note && <span className="stat-note">{note}</span>}
    </div>
  );
}

function StatsGrid({ stats, openPositions }: { stats: TradeStats; openPositions: number }) {
  if (stats.count === 0) {
    return (
      <p className="perf-empty">
        這個區間還沒有賣出的交易。{openPositions > 0 ? `目前還抱著 ${openPositions} 檔，賣出後才會算進來。` : ""}
      </p>
    );
  }
  const labels = extremeLabels(stats.best, stats.worst);
  return (
    <div className="stat-grid">
      <Figure label="勝率" value={rateText(stats.win_rate)} note={`${stats.wins} 賺／${stats.losses} 賠${stats.flats ? `／${stats.flats} 平` : ""}`} />
      <Figure label="平均賺" value={moneyText(stats.avg_win)} tone={stats.avg_win} note={stats.avg_win_pct == null ? undefined : pctText(stats.avg_win_pct)} />
      <Figure label="平均賠" value={moneyText(stats.avg_loss)} tone={stats.avg_loss} note={stats.avg_loss_pct == null ? undefined : pctText(stats.avg_loss_pct)} />
      <Figure label="獲利因子" value={factorText(stats.profit_factor, stats.losses === 0)} note="總賺 ÷ 總賠；大於 1 表示賺的總額多於賠的總額" />
      <Figure label="每筆期望值" value={moneyText(stats.expectancy)} tone={stats.expectancy} note={pctText(stats.expectancy_pct)} />
      <Figure label="平均持有" value={stats.avg_holding_days == null ? "—" : `${stats.avg_holding_days} 天`} />
      {stats.best && <Figure label={labels.best} value={moneyText(stats.best.pnl)} tone={stats.best.pnl} note={`${stats.best.symbol}・${pctText(stats.best.pnl_pct)}`} />}
      {stats.worst && stats.count > 1 && (
        <Figure label={labels.worst} value={moneyText(stats.worst.pnl)} tone={stats.worst.pnl} note={`${stats.worst.symbol}・${pctText(stats.worst.pnl_pct)}`} />
      )}
      <Figure label="合計損益" value={moneyText(stats.total_pnl)} tone={stats.total_pnl} note="NT$" />
    </div>
  );
}

function OriginTable({ report }: { report: PerformanceReport }) {
  const origins: TradeOrigin[] = ["ai", "manual", "mixed", "playbook"];
  // 混合 and 規則 only when there is something to show.
  const shown = origins.filter((o) => o === "ai" || o === "manual" || (report.by_origin[o]?.count ?? 0) > 0);
  return (
    <div className="table-wrap paper-table-wrap">
      <table className="paper-table perf-origin-table">
        <thead>
          <tr>
            <th scope="col">來源</th>
            <th scope="col" className="num">筆數</th>
            <th scope="col" className="num">勝率</th>
            <th scope="col" className="num">平均每筆</th>
            <th scope="col" className="num">獲利因子</th>
            <th scope="col" className="num">合計損益</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((origin) => {
            const s = report.by_origin[origin] as TradeStats;
            return (
              <tr key={origin}>
                <th scope="row" className="paper-stock-cell">
                  <span className="paper-stock-name">{ORIGIN_LABEL[origin]}</span>
                  <span className="paper-sub">{ORIGIN_NOTE[origin]}</span>
                </th>
                <td className="num">{s.count}</td>
                <td className="num">{rateText(s.win_rate)}</td>
                <td className={`num ${toneClass(s.expectancy)}`}>{s.count ? `${moneyText(s.expectancy)}（${pctText(s.expectancy_pct)}）` : "—"}</td>
                <td className="num">{s.count ? factorText(s.profit_factor, s.losses === 0) : "—"}</td>
                <td className={`num ${toneClass(s.total_pnl)}`}>{s.count ? moneyText(s.total_pnl) : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {report.by_origin.ai.count === 0 && (
        <p className="note perf-note">還沒有完全由 AI 提案完成的交易；接受 AI 提案下單並賣出後，這裡會開始比較。</p>
      )}
    </div>
  );
}

function TradesTable({ trades }: { trades: ClosedTrade[] }) {
  return (
    <div className="table-wrap paper-table-wrap">
      <table className="paper-table perf-trades-table">
        <thead>
          <tr>
            <th scope="col">股票</th>
            <th scope="col">買進日</th>
            <th scope="col">賣出日</th>
            <th scope="col" className="num">持有天數</th>
            <th scope="col" className="num">損益（NT$）</th>
            <th scope="col" className="num">報酬</th>
            <th scope="col">來源</th>
          </tr>
        </thead>
        <tbody>
          {trades.map((t) => (
            <tr key={`${t.symbol}|${t.opened_on}|${t.closed_on}|${t.cost}`}>
              <th scope="row" className="paper-stock-cell">{t.symbol}</th>
              <td>{t.opened_on}</td>
              <td>{t.closed_on}</td>
              <td className="num">{t.holding_days}</td>
              <td className={`num ${toneClass(t.pnl)}`}>{moneyText(t.pnl)}</td>
              <td className={`num ${toneClass(t.pnl_pct)}`}>{pctText(t.pnl_pct)}</td>
              <td>{ORIGIN_LABEL[t.origin]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Histogram({ buckets }: { buckets: PerformanceReport["histogram"] }) {
  const shares = barShares(buckets);
  return (
    <figure className="perf-hist" aria-label="單筆損益百分比的分布">
      <ol className="perf-hist-bars">
        {buckets.map((bucket, i) => (
          <li key={bucketLabel(bucket)} className="perf-hist-col" data-side={bucketSide(bucket)}>
            <span className="perf-hist-count">{bucket.count || ""}</span>
            <span className="perf-hist-track">
              <span
                className="perf-hist-bar"
                style={{ height: `${Math.round(shares[i] * 100)}%` }}
                role="img"
                aria-label={`${bucketLabel(bucket)}：${bucket.count} 筆`}
              />
            </span>
            <span className="perf-hist-label">{bucketLabel(bucket)}</span>
          </li>
        ))}
      </ol>
    </figure>
  );
}

/** The account's time-weighted index against 加權指數, both 100 at the first day. */
function IndexChart({ points }: { points: PerformancePoint[] }) {
  const model = useMemo(() => {
    const values = points.flatMap((p) => [p.account_index, ...(p.benchmark_index == null ? [] : [p.benchmark_index])]);
    return { ticks: values.length ? niceTicks(Math.min(...values), Math.max(...values), 4) : [], hasBenchmark: points.some((p) => p.benchmark_index != null) };
  }, [points]);
  const n = points.length;
  if (n < 2) {
    return <p className="perf-empty">至少要有兩個交易日的資料才畫得出曲線；明天起這裡會開始累積。</p>;
  }
  const { ticks, hasBenchmark } = model;
  const domain: [number, number] = [ticks[0], ticks[ticks.length - 1]];
  return (
    <figure className="chart-figure paper-chart">
      <ChartFrame
        count={n}
        label={`帳戶與加權指數的報酬指數（起點為 100），${points[0].date} 至 ${points[n - 1].date}`}
        margin={{ top: 12, right: 16, bottom: 26, left: 48 }}
        xAt={(i, plot) => plot.left + (i / (n - 1)) * (plot.right - plot.left)}
        defaultIndex={n - 1}
        readout={(i) => ({
          title: points[i].base ? `起點（${points[i].date} 收盤）` : points[i].date,
          rows: [
            { label: "帳戶（時間加權）", value: points[i].account_index.toFixed(2), color: STRATEGY },
            ...(points[i].benchmark_index != null
              ? [{ label: "加權指數", value: (points[i].benchmark_index as number).toFixed(2), color: BASELINE, dashed: true }]
              : []),
            { label: "距高點", value: pctText(points[i].drawdown_pct), color: "var(--text-3)" },
          ],
        })}
        markers={(i, ctx) => {
          const y = linear(domain, [ctx.plot.bottom, ctx.plot.top]);
          const x = ctx.plot.left + (i / (n - 1)) * (ctx.plot.right - ctx.plot.left);
          const bench = points[i].benchmark_index;
          return (
            <>
              {bench != null && <circle cx={x} cy={y(bench)} r={4} fill={BASELINE} className="chart-dot" />}
              <circle cx={x} cy={y(points[i].account_index)} r={4.5} fill={STRATEGY} className="chart-dot" />
            </>
          );
        }}
      >
        {({ plot, width }) => {
          const x = (i: number) => plot.left + (i / (n - 1)) * (plot.right - plot.left);
          const y = linear(domain, [plot.bottom, plot.top]);
          const account = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.account_index).toFixed(1)}`).join("");
          let bench = "";
          let pen = false;
          points.forEach((p, i) => {
            if (p.benchmark_index == null) {
              pen = false;
              return;
            }
            bench += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(p.benchmark_index).toFixed(1)}`;
            pen = true;
          });
          const labels = sampleIndices(n, width < 520 ? 3 : 5);
          return (
            <>
              {ticks.map((tick) => (
                <g key={tick}>
                  <line className="chart-grid" x1={plot.left} x2={plot.right} y1={y(tick)} y2={y(tick)} />
                  <text x={plot.left - 8} y={y(tick) + 4} textAnchor="end">
                    {tick}
                  </text>
                </g>
              ))}
              {hasBenchmark && <path d={bench} className="chart-line" stroke={BASELINE} strokeDasharray="5 4" />}
              <path d={account} className="chart-line" stroke={STRATEGY} />
              {labels.map((i, k) => (
                <text key={i} x={x(i)} y={plot.bottom + 18} textAnchor={k === 0 ? "start" : k === labels.length - 1 ? "end" : "middle"}>
                  {shortDate(points[i].date)}
                </text>
              ))}
            </>
          );
        }}
      </ChartFrame>
      <ChartLegend
        items={[
          { label: "帳戶（時間加權，起點 100）", color: STRATEGY },
          ...(hasBenchmark ? [{ label: "加權指數（起點 100）", color: BASELINE, dashed: true }] : []),
        ]}
      />
    </figure>
  );
}
