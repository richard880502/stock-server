// Pure helpers for the strategy lab (策略實驗室): turn a validated strategy and a run
// status into plain Traditional Chinese wording. No React, no DOM, no fetching.
import type { StrategyFilter, StrategySpec, StrategyStatus, VerdictLevel } from "@/lib/api/strategy-lab-types";

const MISSING = "—";

/** Thousands separators, at most 2 decimals, no trailing zeros. */
const numberText = (value: number): string => value.toLocaleString("en-US", { maximumFractionDigits: 2 });

/**
 * 12345678.9 元 -> "1,234.57 萬元"; numbers below 10,000 keep up to 2 decimals
 * without trailing zeros ("5", "2.5").
 */
export function formatAmount(value: number, unit: string): string {
  if (unit === "%") return `${numberText(value)}%`;
  if (unit === "元") {
    const abs = Math.abs(value);
    if (abs >= 1e8) return `${numberText(value / 1e8)} 億元`;
    if (abs >= 1e4) return `${numberText(value / 1e4)} 萬元`;
    return `${numberText(value)} 元`;
  }
  return unit === "" ? numberText(value) : `${numberText(value)} ${unit}`;
}

/** One condition in words. */
export function describeFilter(filter: StrategyFilter): string {
  const { label, unit, min, max, equals } = filter;
  if (equals === true) return `${label}：是`;
  if (equals === false) return `${label}：否`;
  if (min !== null && max !== null) {
    return `${label} 介於 ${formatAmount(min, unit)} 到 ${formatAmount(max, unit)}`;
  }
  if (min !== null) return `${label} 至少 ${formatAmount(min, unit)}`;
  if (max !== null) return `${label} 不超過 ${formatAmount(max, unit)}`;
  return `${label}（沒有設定範圍）`;
}

/** "依「法人 60 日買超」由高到低排序，取前 20 檔，每 20 個交易日換股一次" */
export function describeRanking(spec: StrategySpec): string {
  const order = spec.order === "asc" ? "由低到高" : "由高到低";
  return `依「${spec.sort_label}」${order}排序，取前 ${spec.top_n} 檔，每 ${spec.hold_sessions} 個交易日換股一次`;
}

export const STATUS_TEXT: Record<StrategyStatus, string> = {
  rejected: "提案不合規定，沒有執行",
  queued: "排隊中",
  running: "回測中",
  done: "已完成",
  failed: "回測失敗",
};

export const LEVEL_TEXT: Record<VerdictLevel, string> = {
  pass: "通過",
  weak: "有疑慮",
  fail: "未通過",
  insufficient: "樣本不足",
};

/** CSS tone for a verdict level. */
export function levelTone(level: VerdictLevel): "good" | "warn" | "bad" | "muted" {
  if (level === "pass") return "good";
  if (level === "weak") return "warn";
  if (level === "fail") return "bad";
  return "muted";
}

/** True while the run should be polled again. */
export function isPending(status: StrategyStatus): boolean {
  return status === "queued" || status === "running";
}

/** "+12.34%" / "-5.00%" / "—" for null, undefined or non-finite. Always 2 decimals and an explicit sign. */
export function formatSignedPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return MISSING;
  return `${value < 0 ? "-" : "+"}${Math.abs(value).toFixed(2)}%`;
}

/** 0.6875 -> "69%"; null/undefined/non-finite -> "—". */
export function formatShare(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return MISSING;
  return `${(value * 100).toFixed(0)}%`;
}
