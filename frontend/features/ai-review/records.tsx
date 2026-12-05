// Presentational record list and record detail for the AI review (AI 成績單) page.
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { InfoIcon } from "@/components/icons";
import type { AdviceOutcome, ReviewRecord, ReviewRecordDetail } from "@/lib/api/ai-review";
import { formatPrice, shortDate } from "@/lib/format";
import { stockHref } from "@/lib/stock-routes";
import Link from "next/link";
import {
  KIND_LABEL,
  VERDICT_LABEL,
  formatPctValue,
  outcomeAt,
  signalLabel,
  stanceLabel,
  stanceTone,
  verdict,
} from "./format";

/** `2330.TW` → `2330`: the list shows the code without its market suffix. */
const bareCode = (symbol: string) => symbol.replace(/\.(?:TW|TWO)$/, "");

/** Tone class for a percentage that is already signed; flat and unknown stay uncoloured. */
const toneClass = (value: number | null | undefined) =>
  value === null || value === undefined || value === 0 ? "" : value > 0 ? "text-up" : "text-down";

const FIRST_HIT_LABEL: Record<string, string> = {
  target: "先到目標價",
  stop: "先到停損",
  both: "同日觸及兩者",
};

/** Which price level came first, with the day it happened. */
function firstHitLabel(outcome: AdviceOutcome): string {
  const label = outcome.first_hit ? (FIRST_HIT_LABEL[outcome.first_hit] ?? outcome.first_hit) : "—";
  return outcome.hit_date ? `${label} ${shortDate(outcome.hit_date)}` : label;
}

export function RecordsTable(props: {
  records: ReviewRecord[];
  horizon: number;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const { records, horizon, selectedId, onSelect } = props;
  if (records.length === 0) {
    return (
      <EmptyState icon={<InfoIcon size={22} />} title="還沒有記錄">
        產生一次 AI 判讀、多空辯論或交易提案後，這裡就會出現。
      </EmptyState>
    );
  }
  return (
    <div className="table-wrap air-records-wrap">
      <table className="data-table air-records-table">
        <caption className="sr-only">AI 建議與之後的股價表現記錄</caption>
        <thead>
          <tr>
            <th scope="col">股票</th>
            <th scope="col">日期</th>
            <th scope="col">類型</th>
            <th scope="col">AI 立場</th>
            <th scope="col">量化訊號</th>
            <th scope="col">{horizon}日報酬</th>
            <th scope="col">相對大盤</th>
            <th scope="col">結果</th>
            <th scope="col">
              <span className="sr-only">詳情</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {records.map((record) => {
            const outcome = outcomeAt(record, horizon);
            const result = verdict(record.stance, outcome);
            const selected = record.id === selectedId;
            const excluded = record.backdated ? "回溯日期" : record.data_sufficient ? null : "資料不足";
            return (
              <tr key={record.id} className={selected ? "is-selected" : undefined}>
                <th scope="row">
                  <Link href={stockHref(record.symbol)}>
                    {bareCode(record.symbol)} {record.name}
                  </Link>
                  {excluded && (
                    <span className="chip plain" title={excluded}>
                      未列入
                    </span>
                  )}
                </th>
                <td>{shortDate(record.as_of)}</td>
                <td>{KIND_LABEL[record.kind]}</td>
                <td>
                  <span className={`chip air-stance tone-${stanceTone(record.stance)}`}>
                    {stanceLabel(record.stance)}
                  </span>
                </td>
                <td>{signalLabel(record.signal_action)}</td>
                <td className={`num ${toneClass(outcome?.return_pct)}`.trim()}>
                  {outcome ? formatPctValue(outcome.return_pct) : "—"}
                  {outcome && !outcome.final && <span className="muted">（第 {outcome.sessions} 日）</span>}
                </td>
                <td className="num">{formatPctValue(outcome?.excess_pct)}</td>
                <td className={`air-verdict-${result}`}>{VERDICT_LABEL[result]}</td>
                <td>
                  <button
                    type="button"
                    className="button small"
                    aria-pressed={selected}
                    onClick={() => onSelect(record.id)}
                  >
                    詳情
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function RecordDetail(props: {
  record: ReviewRecordDetail | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
}) {
  const { record, loading, error, onClose } = props;
  const title = record ? `${bareCode(record.symbol)} ${record.name}・${KIND_LABEL[record.kind]}` : "建議詳情";
  return (
    <Card
      title={title}
      aside={
        <button type="button" className="button small" onClick={onClose}>
          關閉
        </button>
      }
    >
      {loading && !record && (
        <div className="air-detail-loading" aria-hidden="true">
          <span className="skeleton block" style={{ height: 40 }} />
          <span className="skeleton block" style={{ height: 40 }} />
          <span className="skeleton block" style={{ height: 40 }} />
        </div>
      )}
      {error && (
        <p className="callout info" role="alert">
          {error}
        </p>
      )}
      {record && (
        <>
          <dl className="air-facts">
            <div className="air-fact">
              <dt>資料日</dt>
              <dd>{record.as_of}</dd>
            </div>
            <div className="air-fact">
              <dt>產生時間</dt>
              <dd>{record.created_at.slice(0, 16).replace("T", " ")}</dd>
            </div>
            <div className="air-fact">
              <dt>模型</dt>
              <dd>{record.judge_model ? `${record.model}／評審 ${record.judge_model}` : record.model}</dd>
            </div>
            <div className="air-fact">
              <dt>提示詞版本</dt>
              <dd>{record.prompt_version}</dd>
            </div>
            <div className="air-fact">
              <dt>AI 立場</dt>
              <dd>{stanceLabel(record.stance)}</dd>
            </div>
            <div className="air-fact">
              <dt>量化訊號</dt>
              <dd>{signalLabel(record.signal_action)}</dd>
            </div>
            {record.entry_price !== null && (
              <div className="air-fact">
                <dt>進場價</dt>
                <dd>{formatPrice(record.entry_price)}</dd>
              </div>
            )}
            {record.stop_loss !== null && (
              <div className="air-fact">
                <dt>停損</dt>
                <dd>{formatPrice(record.stop_loss)}</dd>
              </div>
            )}
            {record.take_profit !== null && (
              <div className="air-fact">
                <dt>目標價</dt>
                <dd>{formatPrice(record.take_profit)}</dd>
              </div>
            )}
            {record.horizon_days !== null && (
              <div className="air-fact">
                <dt>預期持有</dt>
                <dd>{record.horizon_days} 日</dd>
              </div>
            )}
            {record.confidence && (
              <div className="air-fact">
                <dt>信心</dt>
                <dd>{record.confidence}</dd>
              </div>
            )}
          </dl>
          {record.headline && !record.text.startsWith(record.headline) && (
            <p className="air-headline">{record.headline}</p>
          )}
          <p className="air-text">{record.text}</p>
          {record.outcomes.length === 0 ? (
            <p className="note">還沒有成效資料，下一個交易日收盤後開始計算。</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table air-outcome-table">
                <caption className="sr-only">建議之後各期間的實際表現</caption>
                <thead>
                  <tr>
                    <th scope="col">期間</th>
                    <th scope="col">報酬</th>
                    <th scope="col">大盤</th>
                    <th scope="col">超額</th>
                    <th scope="col">最大漲幅</th>
                    <th scope="col">最大回檔</th>
                    <th scope="col">價位</th>
                  </tr>
                </thead>
                <tbody>
                  {[...record.outcomes]
                    .sort((a, b) => a.horizon - b.horizon)
                    .map((outcome) => (
                      <tr key={outcome.horizon}>
                        <td>
                          {outcome.horizon} 日
                          {!outcome.final && <span className="muted">（進行中）</span>}
                        </td>
                        <td className={`num ${toneClass(outcome.return_pct)}`.trim()}>
                          {formatPctValue(outcome.return_pct)}
                        </td>
                        <td className="num">{formatPctValue(outcome.benchmark_return_pct)}</td>
                        <td className={`num ${toneClass(outcome.excess_pct)}`.trim()}>
                          {formatPctValue(outcome.excess_pct)}
                        </td>
                        <td className="num">{formatPctValue(outcome.max_gain_pct)}</td>
                        <td className="num">{formatPctValue(outcome.max_drawdown_pct)}</td>
                        <td>{firstHitLabel(outcome)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
          {record.evidence !== null && (
            <details className="air-evidence">
              <summary>當時給模型看的資料</summary>
              <pre>{JSON.stringify(record.evidence, null, 2)}</pre>
            </details>
          )}
        </>
      )}
    </Card>
  );
}
