// Pure helpers of the paper performance report (績效報表): labels and chart geometry inputs.
import type { DrawdownInfo, HistogramBucket, PerformanceWindow, TradeOrigin } from "@/lib/api/paper-performance";
import { formatSigned } from "@/lib/format";

export const WINDOWS: { value: PerformanceWindow; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "1m", label: "近 1 月" },
  { value: "3m", label: "近 3 月" },
  { value: "ytd", label: "今年" },
];

export const ORIGIN_LABEL: Record<TradeOrigin, string> = {
  ai: "AI 提案",
  manual: "自己下單",
  mixed: "混合",
  playbook: "規則",
};

export const ORIGIN_NOTE: Record<TradeOrigin, string> = {
  ai: "買進與賣出都是接受 AI 提案的單",
  manual: "買進與賣出都是自己下的單",
  mixed: "例如依 AI 提案買進、自己決定賣出",
  playbook: "買進與賣出都是站上規則自動下的單",
};

/** "+2.35%" / "−1.20%"; null as an em dash. */
export const pctText = (value: number | null | undefined, digits = 2): string =>
  value == null ? "—" : `${formatSigned(value, digits)}%`;

/** A ratio (0.4) as "40%". */
export const rateText = (value: number | null | undefined): string =>
  value == null ? "—" : `${(value * 100).toFixed(0)}%`;

export const moneyText = (value: number | null | undefined): string =>
  value == null ? "—" : formatSigned(Math.round(value), 0);

export const factorText = (value: number | null | undefined, noLoss = false): string =>
  value == null ? (noLoss ? "沒有虧損" : "—") : value.toFixed(2);

/** The bucket holding trades with exactly zero P&L: neither a gain nor a loss. */
export const isFlatBucket = (bucket: HistogramBucket): boolean => bucket.lo === 0 && bucket.hi === 0;

/** Label of a histogram bucket: "<−20%", "−1~0%", "持平", "≥20%". */
export function bucketLabel(bucket: HistogramBucket): string {
  if (isFlatBucket(bucket)) return "持平";
  const edge = (v: number) => (v < 0 ? `−${Math.abs(v)}` : String(v));
  if (bucket.lo === null) return `<${edge(bucket.hi as number)}%`;
  if (bucket.hi === null) return `≥${edge(bucket.lo)}%`;
  return `${edge(bucket.lo)}~${edge(bucket.hi)}%`;
}

/** Losses are the green side in this market, gains the red side; exactly zero is neutral. */
export const bucketSide = (bucket: HistogramBucket): "up" | "down" | "flat" =>
  isFlatBucket(bucket) ? "flat" : bucket.hi !== null && bucket.hi <= 0 ? "down" : "up";

/** Names for the extremes without calling a profit a "loss": all wins or all losses are possible. */
export function extremeLabels(best: { pnl: number } | null, worst: { pnl: number } | null) {
  return {
    best: best && best.pnl <= 0 ? "虧最少的一筆" : "最賺的一筆",
    worst: worst && worst.pnl >= 0 ? "賺最少的一筆" : "最賠的一筆",
  };
}

/** Bar heights as a share of the tallest bucket (0..1). */
export function barShares(buckets: HistogramBucket[]): number[] {
  const max = Math.max(0, ...buckets.map((b) => b.count));
  return buckets.map((b) => (max === 0 ? 0 : b.count / max));
}

/** One plain sentence on a drawdown. */
export function drawdownText(dd: DrawdownInfo | null): string {
  if (!dd) return "—";
  if (dd.depth_pct === 0) return "期間內沒有回落";
  const state = dd.recovered ? `${dd.recovered_date} 已回到高點` : "尚未回到高點";
  return `${dd.peak_date} 高點 → ${dd.trough_date} 低點，${state}`;
}
