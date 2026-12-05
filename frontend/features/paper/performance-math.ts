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
};

export const ORIGIN_NOTE: Record<TradeOrigin, string> = {
  ai: "買進與賣出都是接受 AI 提案的單",
  manual: "買進與賣出都是自己下的單",
  mixed: "例如依 AI 提案買進、自己決定賣出",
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

/** Label of a histogram bucket: "<−20%", "−1% ~ 0%", "≥20%". */
export function bucketLabel(bucket: HistogramBucket): string {
  const edge = (v: number) => (v < 0 ? `−${Math.abs(v)}` : String(v));
  if (bucket.lo === null) return `<${edge(bucket.hi as number)}%`;
  if (bucket.hi === null) return `≥${edge(bucket.lo)}%`;
  return `${edge(bucket.lo)}~${edge(bucket.hi)}%`;
}

/** Losses are the green side in this market, gains the red side; the bucket holding 0 is a gain. */
export const bucketSide = (bucket: HistogramBucket): "up" | "down" =>
  bucket.hi !== null && bucket.hi <= 0 ? "down" : "up";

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
