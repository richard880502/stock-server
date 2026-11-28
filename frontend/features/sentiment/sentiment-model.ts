/**
 * Pure helpers behind 輿論: wording, share bars, history series, divergence read-out.
 * Sentiment is attention and tone, never a signal: nothing here picks a price colour or advice.
 */
import type { Attention, StockCrowd, StockMedia, WindowInfo } from "@/lib/api/sentiment";
import { stockHref } from "@/lib/stock-routes";

/** Below this many classified items / votes the ratio and its label are hidden. */
export const MIN_SAMPLE = 5;
export const UNDER_SAMPLE_NOTE = "樣本不足 5 則，不顯示比例";
export const DISCLAIMER = "這是關注度與語氣，不是買賣訊號。";
export const SECTION_SUB = "媒體報導與股板討論的關注度與語氣；這是關注度，不是買賣訊號。";

export type Level = "high" | "normal" | "low" | "unknown";

/** A resource as the views see it; `unavailable` = the API has no such route (older server). */
export type LayerView<T> =
  | { phase: "loading" }
  | { phase: "error"; message: string }
  | { phase: "unavailable" }
  | { phase: "ready"; data: T };

const num = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);
const count = (value: unknown): number => Math.max(0, num(value) ?? 0);

export function normalizeLevel(level: unknown): Level {
  return level === "high" || level === "normal" || level === "low" ? level : "unknown";
}

export const LEVEL_LABEL: Record<Level, string> = {
  high: "明顯升溫",
  normal: "與平常相當",
  low: "偏少",
  unknown: "資料不足",
};
export const levelLabel = (level: unknown): string => LEVEL_LABEL[normalizeLevel(level)];

/**
 * Level for a market-list row, which carries only z: ≥ 2 升溫, ≤ −1 偏少 (the stock routes send
 * their own `level`; list rows do not, so this is a display convention).
 */
export function levelFromZ(z: number | null | undefined): Level {
  const value = num(z);
  if (value === null) return "unknown";
  return value >= 2 ? "high" : value <= -1 ? "low" : "normal";
}

function trimNumber(value: number): string {
  return value.toFixed(1).replace(/\.0$/, "");
}

/** The Taipei calendar date (YYYY-MM-DD) of a moment, whatever the viewer's timezone. */
export function taipeiDate(moment: Date): string {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(moment)
      .map((part) => [part.type, part.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export type WindowLabel = "近 24 小時" | "當日";

/**
 * How to name a layer's `today` block: 「近 24 小時」 when the server says the window is 24 hours
 * long and the as-of date is today in Taipei (the window then ends now, so at 01:00 or on a
 * Sunday it still holds a day's worth); 「當日」 for a past date or an older API.
 */
export function windowLabel(block: WindowInfo | null | undefined, asOf: string | null | undefined, now: Date | null): WindowLabel {
  if (block?.window_hours == null || !asOf || !now) return "當日";
  return asOf === taipeiDate(now) ? "近 24 小時" : "當日";
}

/** A home-card list title with its window, e.g. 「媒體報導最多（近 24 小時）」; bare while loading. */
export function heatTitle(base: string, data: (WindowInfo & { as_of?: string | null }) | null, now: Date | null): string {
  return data ? `${base}（${windowLabel(data, data.as_of, now)}）` : base;
}

/**
 * 「為平常的 N 倍」 from the window's count ÷ the baseline mean when the mean is positive;
 * otherwise the z score alone; null when neither is usable. Never "∞" or "NaN". A count of 0
 * (a quiet stock: nothing in the whole window) says so in words, since "0 倍" reads as a collapse.
 */
export function attentionLine(
  todayCount: number | null | undefined,
  attention: Attention | null | undefined,
  label: WindowLabel = "當日",
): string | null {
  const mean = num(attention?.baseline_mean);
  const today = num(todayCount);
  if (today === 0) return mean !== null && mean > 0 ? `${label}尚無；平常每日約 ${trimNumber(mean)}` : `${label}尚無`;
  if (mean !== null && mean > 0 && today !== null && today > 0) return `為平常的 ${trimNumber(today / mean)} 倍`;
  const z = num(attention?.z);
  return z === null ? null : `z 值 ${trimNumber(z)}`;
}

/* ---- Share bars ----------------------------------------------------------------------- */

export type Share = { key: string; label: string; count: number; pct: number | null };
export type Shares = {
  total: number;
  /** Enough of a sample to show ratios and the label. */
  enough: boolean;
  parts: Share[];
  note: string | null;
};

function shares(parts: { key: string; label: string; count: number }[]): Shares {
  const total = parts.reduce((sum, part) => sum + part.count, 0);
  const enough = total >= MIN_SAMPLE;
  return {
    total,
    enough,
    parts: parts.map((part) => ({ ...part, pct: enough && total > 0 ? part.count / total : null })),
    note: enough ? null : UNDER_SAMPLE_NOTE,
  };
}

/** 偏多 / 中性 / 偏空 shares over the classified items. */
export const toneShares = (c: { bullish?: number | null; neutral?: number | null; bearish?: number | null } | null | undefined): Shares =>
  shares([
    { key: "bullish", label: "偏多", count: count(c?.bullish) },
    { key: "neutral", label: "中性", count: count(c?.neutral) },
    { key: "bearish", label: "偏空", count: count(c?.bearish) },
  ]);

/** 推 / 噓 shares. */
export const moodShares = (c: { pushes?: number | null; boos?: number | null } | null | undefined): Shares =>
  shares([
    { key: "push", label: "推", count: count(c?.pushes) },
    { key: "boo", label: "噓", count: count(c?.boos) },
  ]);

/** The server's tone / mood label, only when the sample is large enough. */
export function visibleLabel(label: string | null | undefined, sample: number | null | undefined): string | null {
  const n = num(sample);
  return label && n !== null && n >= MIN_SAMPLE ? label : null;
}

export const percent = (ratio: number): string => `${Math.round(ratio * 100)}%`;

/* ---- History -------------------------------------------------------------------------- */

export type Bar = { date: string; value: number | null; height: number };

/** Daily values → bars scaled to the series maximum (a missing day is a gap, not a zero). */
export function historyBars<T extends { date?: string | null }>(rows: T[] | null | undefined, pick: (row: T) => unknown): Bar[] {
  const points = (rows ?? []).map((row) => ({ date: row.date ?? "", value: num(pick(row)) }));
  const max = Math.max(0, ...points.map((p) => p.value ?? 0));
  return points.map((p) => ({ ...p, height: p.value === null || max === 0 ? 0 : Math.max(p.value > 0 ? 0.06 : 0, p.value / max) }));
}

export function historySummary(bars: Bar[], unit: string): string {
  const known = bars.filter((bar) => bar.value !== null);
  if (known.length === 0) return "近期每日資料不足";
  const total = known.reduce((sum, bar) => sum + (bar.value ?? 0), 0);
  const peak = known.reduce((best, bar) => ((bar.value ?? 0) > (best.value ?? 0) ? bar : best));
  return `近 ${bars.length} 日合計 ${total} ${unit}；最多的一天是 ${peak.date.slice(5).replace("-", "/")}，${peak.value} ${unit}`;
}

/* ---- Divergence ----------------------------------------------------------------------- */

/** One factual sentence when the two layers disagree (or agree on heat), else null. No advice. */
export function divergenceLine(
  media: Attention | null | undefined,
  crowd: Attention | null | undefined,
): string | null {
  const m = normalizeLevel(media?.level);
  const c = normalizeLevel(crowd?.level);
  const crowdHot = c === "high" || crowd?.sudden === true;
  const mediaCool = m === "normal" || m === "low";
  const crowdCool = (c === "normal" || c === "low") && crowd?.sudden !== true;
  if (m === "high" && crowdHot) return "媒體與股板同時升溫。";
  if (m === "high" && crowdCool) return "媒體報導升溫，股板討論沒有跟上。";
  if (crowdHot && mediaCool) return "股板討論升溫，但沒有相應的新聞。";
  return null;
}

/* ---- Time, links, labels -------------------------------------------------------------- */

/** 「5 分鐘前」 / 「3 小時前」 / 「2 天前」; "—" when the time is missing or unreadable. */
export function relativeTime(iso: string | null | undefined, now: Date | null): string {
  if (!iso || !now) return "—";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "—";
  const minutes = Math.floor((now.getTime() - then) / 60_000);
  if (minutes < 1) return "剛剛";
  if (minutes < 60) return `${minutes} 分鐘前`;
  if (minutes < 60 * 24) return `${Math.floor(minutes / 60)} 小時前`;
  return `${Math.floor(minutes / (60 * 24))} 天前`;
}

export function dataThroughLabel(iso: string | null | undefined, now: Date | null): string | null {
  if (!iso || Number.isNaN(Date.parse(iso))) return null;
  return `資料更新於 ${relativeTime(iso, now)}`;
}

/** Only http(s) links are ever rendered as links. */
export function safeUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

/** `rss:example.com` → example.com; falls back to the link's host. */
export function sourceHost(source: string | null | undefined, url: string | null | undefined): string {
  const fromSource = source?.includes(":") ? source.slice(source.indexOf(":") + 1) : source;
  if (fromSource && fromSource.trim()) return fromSource.trim();
  const safe = safeUrl(url);
  return safe ? new URL(safe).host : "—";
}

export const HEADLINE_LABEL: Record<string, string> = { bullish: "偏多", neutral: "中性", bearish: "偏空" };
export const headlineLabel = (label: string | null | undefined): string => (label ? (HEADLINE_LABEL[label] ?? "未分類") : "未分類");

export const COVERAGE_NOTE: Record<string, string> = {
  search: "此股票以關鍵字搜尋補充，涵蓋較不完整",
  none: "目前沒有收錄到這檔股票的新聞",
};

export const CATEGORY_ORDER = ["標的", "請益", "新聞", "其他"];

export function categoryChips(categories: Record<string, number | null> | null | undefined): { name: string; count: number }[] {
  const entries = Object.entries(categories ?? {}).filter(([, v]) => num(v) !== null) as [string, number][];
  const known = CATEGORY_ORDER.filter((name) => entries.some(([k]) => k === name)).map((name) => ({ name, count: count(categories?.[name]) }));
  const rest = entries.filter(([k]) => !CATEGORY_ORDER.includes(k)).map(([name, v]) => ({ name, count: count(v) }));
  return [...known, ...rest];
}

export const sentimentHref = (symbol: string): string => stockHref(symbol, "sentiment");

/** Counts shown as text; "—" when absent. */
export const countText = (value: number | null | undefined): string => (num(value) === null ? "—" : String(value));

/** True when a stock layer carries nothing but zeros (a quiet stock, not an error). */
export const mediaIsEmpty = (media: StockMedia): boolean => count(media.window?.count) === 0 && count(media.today?.count) === 0;
export const crowdIsEmpty = (crowd: StockCrowd): boolean => count(crowd.window?.posts) === 0 && count(crowd.today?.posts) === 0;
