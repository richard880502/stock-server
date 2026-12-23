import Link from "next/link";
import { WatchlistStar } from "@/components/watchlist-star";
import type { ScreenerEntry, ScreenerMeta } from "@/lib/api/types";
import { backtestHref, stockHref } from "@/lib/stock-routes";
import { cellValue, formatScreenerValue, resolveColumn, toneOf } from "./screener-model";
import { ColumnValue, HighlightChips, ScoreBar } from "./screener-parts";

/** How many numbers an expanded row shows before anything is unfolded. */
const MAX_KEY_NUMBERS = 12;

/**
 * What put this stock on the list, most important first: the sort value, the metrics the
 * filters test and, when sorted by a score, that score's inputs.
 */
function keyNumbers(meta: ScreenerMeta, sort: string, conditions: string[]): string[] {
  const inputs = meta.factors.find((f) => f.key === sort)?.inputs ?? [];
  const keys = [sort, ...conditions, ...inputs.map((input) => input.key.replace(/^-/, ""))];
  return [...new Set(keys)].slice(0, MAX_KEY_NUMBERS);
}

/** How one score is built: its inputs and weights from the meta, folded behind 「計算方式」. */
function Composition({ meta, factorKey }: { meta: ScreenerMeta; factorKey: string }) {
  const factor = meta.factors.find((f) => f.key === factorKey);
  if (!factor || factor.inputs.length === 0) return null;
  return (
    <details className="sc-recipe">
      <summary>計算方式</summary>
      {factor.description && <p>{factor.description}</p>}
      <ul className="sc-recipe-list">
        {factor.inputs.map((input) => {
          const label = resolveColumn(meta, input.key.replace(/^-/, "")).label;
          const invert = input.invert || input.key.startsWith("-");
          const note = input.absolute
            ? invert ? "取絕對值，越小越好" : "取絕對值，越大越好"
            : invert ? "越低越好" : "";
          return (
            <li key={input.key} title={note || undefined}>
              {label}
              {note && <small>（{note}）</small>}
              <span className="num"> · {Math.round(input.weight * 100)}%</span>
            </li>
          );
        })}
      </ul>
    </details>
  );
}

/**
 * The expanded part of a row: the actions and the numbers behind the selection; highlights, every
 * score with its recipe and every metric by group stay folded.
 */
export function RowDetail({
  entry,
  meta,
  sort,
  conditions,
}: {
  entry: ScreenerEntry;
  meta: ScreenerMeta;
  sort: string;
  conditions: string[];
}) {
  const scoreKeys = [
    "composite",
    ...meta.factors.map((f) => f.key),
    ...Object.keys(entry.scores).filter((key) => !meta.factors.some((f) => f.key === key)),
  ].filter((key, i, all) => all.indexOf(key) === i);
  const groups = meta.groups.filter((g) => g.key !== "score");
  return (
    <div className="sc-detail">
      <div className="sc-detail-actions">
        <Link className="button small primary" href={stockHref(entry.symbol)}>
          開啟個股頁
        </Link>
        <Link className="button small" href={backtestHref(entry.symbol)}>
          策略回測
        </Link>
        <WatchlistStar symbol={entry.symbol} variant="labeled" />
      </div>

      <section className="sc-detail-section">
        <h3>入選條件與排序</h3>
        <dl className="sc-metric-grid">
          {keyNumbers(meta, sort, conditions).map((key) => {
            const column = resolveColumn(meta, key);
            return (
              <div key={key} title={column.description || undefined}>
                <dt>{column.label}</dt>
                <dd>
                  <ColumnValue entry={entry} column={column} />
                </dd>
              </div>
            );
          })}
        </dl>
      </section>

      {entry.highlights.length > 0 && (
        <details className="sc-detail-group">
          <summary>亮點</summary>
          <HighlightChips highlights={entry.highlights} all />
        </details>
      )}

      <details className="sc-detail-group">
        <summary>因子分數（0–100，全市場百分位）</summary>
        <ul className="sc-score-list">
          {scoreKeys.map((key) => (
            <li key={key}>
              <span className="sc-score-name">{resolveColumn(meta, key).label}</span>
              <ScoreBar value={key === "composite" ? entry.composite : (entry.scores[key] ?? null)} digits={1} />
              <Composition meta={meta} factorKey={key} />
            </li>
          ))}
        </ul>
        <p className="note">多因子參考分把有資料的因子依權重合成；缺資料的因子不計入，也不會被當成 0 分。</p>
      </details>

      {groups.map((group) => {
        const metrics = meta.metrics.filter((m) => m.group === group.key);
        if (metrics.length === 0) return null;
        return (
          <details key={group.key} className="sc-detail-group">
            <summary>{group.label}</summary>
            <dl className="sc-metric-grid">
              {metrics.map((metric) => {
                const value = cellValue(entry, metric.key);
                const column = resolveColumn(meta, metric.key);
                const tone = toneOf(value, column.signed);
                return (
                  <div key={metric.key} title={metric.description || undefined}>
                    <dt>{metric.label}</dt>
                    <dd className={`num ${tone === "up" ? "text-up" : tone === "down" ? "text-down" : ""}`}>
                      {formatScreenerValue(value, { key: metric.key, unit: metric.unit, decimals: metric.decimals, signed: column.signed })}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </details>
        );
      })}
    </div>
  );
}
