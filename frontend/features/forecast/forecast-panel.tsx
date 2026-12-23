"use client";

import { FormEvent, useState } from "react";
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { ChevronDownIcon, FlaskIcon, InfoIcon } from "@/components/icons";
import { ResearchTable } from "@/components/research-table";
import { Stat } from "@/components/stat";
import { ScenarioChart } from "@/components/charts/scenario-chart";
import { RateLimitNotice } from "@/components/rate-limit-notice";
import { rateLimitInfo } from "@/lib/api/rate-limit";
import { createForecast, syncSymbol } from "@/lib/api/endpoints";
import type { ForecastReport } from "@/lib/api/types";
import { useScrollIntoViewOnStart } from "@/lib/use-scroll-into-view";
import { formatPrice, formatRatio } from "@/lib/format";

/** Fewer walk-forward windows than this make the coverage figure too thin to lean on. */
const MIN_WINDOWS = 10;

/**
 * The 10–90% range and how often such ranges held in the past. Deliberately shows no median,
 * expected return or hit rate: neither model showed any skill at calling direction.
 */
export function RangeResult({ report }: { report: ForecastReport }) {
  const last = report.points[report.points.length - 1];
  if (!last) return null;
  const { windows, interval_coverage: coverage } = report.evaluation;
  return (
    <div className="result-stack">
      <div className="result-hero">
        <Stat
          label={`${report.horizon} 日後的 10–90% 範圍`}
          valueClassName="result-hero-value"
          value={`${formatPrice(last.lower)} – ${formatPrice(last.upper)}`}
          note={`最後收盤 ${formatPrice(report.last_close)}；約八成的模擬路徑落在此範圍`}
        />
        <Stat
          label="80% 範圍涵蓋率"
          value={formatRatio(coverage)}
          note={`過去 ${windows} 個不重疊窗口中，實際收盤落在範圍內的比例`}
        />
      </div>
      <p className="note">
        範圍偏上或偏下，只是反映觀察窗口內已經發生的漲跌，不代表接下來會往那邊走。
      </p>

      {windows < MIN_WINDOWS && (
        <p className="callout">
          <InfoIcon size={16} />
          <span>驗證窗口偏少，涵蓋率僅供參考；請補足歷史資料後再看。</span>
        </p>
      )}

      <ScenarioChart report={report} />

      <details className="disclosure">
        <summary>
          <span>每日範圍價格表（{report.points.length} 日）</span>
          <ChevronDownIcon size={16} />
        </summary>
        <div className="disclosure-body">
          <ResearchTable label="每日波動範圍價格表" headers={["交易日", "範圍下緣 (10%)", "範圍上緣 (90%)"]}>
            {report.points.map((p) => (
              <tr key={p.trading_date}>
                <td>{p.trading_date}</td>
                <td>{formatPrice(p.lower)}</td>
                <td>{formatPrice(p.upper)}</td>
              </tr>
            ))}
          </ResearchTable>
        </div>
      </details>

      {report.warnings.length > 0 && (
        <div className="note-list">
          {report.warnings.map((w) => (
            <p className="note" key={w}>
              {w}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}

export function ForecastPanel({ symbol, asOf }: { symbol: string; asOf: string }) {
  const [horizon, setHorizon] = useState(5);
  const [lookback, setLookback] = useState(120);
  const [report, setReport] = useState<ForecastReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncNote, setSyncNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run(event?: FormEvent) {
    event?.preventDefault();
    setLoading(true);
    setError(null);
    setReport(null);
    try {
      setReport(
        await createForecast({ symbol: symbol.trim(), as_of: asOf, horizon, lookback, model: "bootstrap" }),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "無法計算波動範圍");
    } finally {
      setLoading(false);
    }
  }

  async function syncHistory() {
    setSyncing(true);
    setError(null);
    setSyncNote(null);
    setReport(null);
    const start = new Date(`${asOf}T00:00:00Z`);
    start.setUTCDate(start.getUTCDate() - Math.ceil(lookback * 1.8) - 90);
    try {
      await syncSymbol({
        symbol: symbol.trim(),
        start: start.toISOString().slice(0, 10),
        end: asOf,
      });
      setSyncNote("官方日 K 同步完成，可重新計算波動範圍。");
    } catch (e) {
      setError(e instanceof Error ? e.message : "歷史資料同步失敗");
    } finally {
      setSyncing(false);
    }
  }

  useScrollIntoViewOnStart(loading, "forecast-result");

  return (
    <div className="workbench">
      <Card as="div" title="範圍設定">
        <form className="form-stack" onSubmit={run}>
          <div className="field-row">
            <label className="field">
              <span className="field-label">往後期間</span>
              <select className="input" value={horizon} onChange={(e) => setHorizon(Number(e.target.value))}>
                {[1, 5, 20].map((n) => (
                  <option key={n} value={n}>
                    {n} 個交易日
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">歷史觀察窗口</span>
              <select className="input" value={lookback} onChange={(e) => setLookback(Number(e.target.value))}>
                {[60, 120, 250, 512].map((n) => (
                  <option key={n} value={n}>
                    {n} 根日 K
                  </option>
                ))}
              </select>
            </label>
          </div>
          <button className="button primary block" disabled={loading || syncing}>
            {loading ? (
              <>
                <span className="spinner small" aria-hidden="true" />
                正在計算範圍
              </>
            ) : (
              "計算波動範圍"
            )}
          </button>
          <button className="button block" type="button" disabled={loading || syncing} onClick={syncHistory}>
            {syncing ? (
              <>
                <span className="spinner small" aria-hidden="true" />
                正在同步官方日 K
              </>
            ) : (
              "同步官方日 K"
            )}
          </button>
          {syncNote && (
            <p className="callout info" role="status">
              <InfoIcon size={16} />
              <span>{syncNote}</span>
            </p>
          )}
          <p className="note">
            這個範圍不會用於策略回測的進出場判斷。
          </p>
        </form>
      </Card>

      <div id="forecast-result" className="scroll-target">
        <Card
          as="div"
          title="波動範圍與涵蓋率"
          sub={report ? `資料截止 ${report.data_through}` : undefined}
          className="result-card"
        >
          {error && rateLimitInfo(error) && (
            <RateLimitNotice message={error} retryAfterSeconds={rateLimitInfo(error)?.retryAfterSeconds ?? null} />
          )}
          {error && !rateLimitInfo(error) && (
            <div className="inline-error" role="alert">
              <p>
                <strong>無法計算波動範圍。</strong> {error}
              </p>
              <p className="field-hint">
                若是歷史資料不足，可先按左側「同步官方日 K」，完成後再計算一次。
              </p>
            </div>
          )}
          {loading ? (
            <div className="result-stack" aria-busy="true" role="status" aria-label="正在計算波動範圍">
              <div className="progress-line" />
              <span className="skeleton block" style={{ height: 88 }} />
              <span className="skeleton block" style={{ height: 300 }} />
            </div>
          ) : report ? (
            <RangeResult report={report} />
          ) : (
            !error && (
              <EmptyState icon={<FlaskIcon size={22} />} title="看看過去的波動有多大">
                選擇期間與觀察窗口，查看價格可能的波動範圍，以及這種範圍過去涵蓋實際收盤的比例。
              </EmptyState>
            )
          )}
        </Card>
      </div>
    </div>
  );
}
