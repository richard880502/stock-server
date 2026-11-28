import type { ReactNode } from "react";
import {
  historySummary,
  levelLabel,
  normalizeLevel,
  percent,
  type Bar,
  type Shares,
} from "./sentiment-model";

/** Attention level as text in a neutral chip; "明顯升溫" gets the accent tint, never a price colour. */
export function LevelChip({ level }: { level: unknown }) {
  const value = normalizeLevel(level);
  return (
    <span className={`chip plain sent-chip${value === "high" ? " is-high" : ""}`} data-level={value}>
      {levelLabel(value)}
    </span>
  );
}

export function SuddenBadge() {
  return <span className="chip plain sent-chip is-high">突然受關注</span>;
}

/**
 * A segmented bar with a text legend: counts always, percentages and the label only when the
 * sample is large enough. Segments differ by shade and by the legend text, not by colour alone.
 */
export function ShareBar({ title, shares, label }: { title: string; shares: Shares; label?: string | null }) {
  const summary = shares.parts
    .map((part) => `${part.label} ${part.count}${part.pct !== null ? `（${percent(part.pct)}）` : ""}`)
    .join("、");
  return (
    <div className="sent-share">
      <div className="sent-share-head">
        <span className="sent-share-title">{title}</span>
        {label && <strong>{label}</strong>}
      </div>
      {shares.enough && (
        <div className="sent-bar" role="img" aria-label={`${title}：${summary}`}>
          {shares.parts.map((part) => (
            <span key={part.key} className={`sent-seg seg-${part.key}`} style={{ flexGrow: part.count }} />
          ))}
        </div>
      )}
      <ul className="sent-legend">
        {shares.parts.map((part) => (
          <li key={part.key} className={`seg-${part.key}`}>
            <span className="sent-swatch" aria-hidden="true" />
            {part.label} <span className="mono">{part.count}</span>
            {part.pct !== null && <span className="sent-pct">（{percent(part.pct)}）</span>}
          </li>
        ))}
      </ul>
      {shares.note && <p className="sent-note">{shares.note}</p>}
    </div>
  );
}

/** Daily counts as small bars, with the text equivalent as its label. */
export function MiniBars({ title, bars, unit }: { title: string; bars: Bar[]; unit: string }) {
  const summary = historySummary(bars, unit);
  return (
    <figure className="sent-history">
      <figcaption>{title}</figcaption>
      {bars.length === 0 ? (
        <p className="sent-note">近期每日資料不足</p>
      ) : (
        <div className="sent-minibars" role="img" aria-label={`${title}：${summary}`}>
          {bars.map((bar, index) => (
            <span key={`${bar.date}-${index}`} className="sent-col" title={`${bar.date} ${bar.value ?? "—"} ${unit}`}>
              <span className="sent-col-fill" style={{ height: `${Math.round(bar.height * 100)}%` }} />
            </span>
          ))}
        </div>
      )}
    </figure>
  );
}

export function Metric({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="sent-metric">
      <span className="sent-metric-label">{label}</span>
      <strong className="sent-metric-value">{value}</strong>
      {hint && <span className="sent-metric-hint">{hint}</span>}
    </div>
  );
}

export function LayerSkeleton({ label }: { label: string }) {
  return (
    <div className="sent-skeleton" role="status" aria-busy="true" aria-label={label}>
      <span className="skeleton line" style={{ width: "60%" }} />
      <span className="skeleton block" style={{ height: "4.5rem" }} />
      <span className="skeleton line" style={{ width: "80%" }} />
      <span className="skeleton line" style={{ width: "70%" }} />
    </div>
  );
}

export function LayerError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <p className="today-error note" role="alert">
      <span>{message}</span>
      <button type="button" className="button small" onClick={onRetry}>
        重試
      </button>
    </p>
  );
}
