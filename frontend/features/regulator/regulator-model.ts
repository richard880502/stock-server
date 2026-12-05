/**
 * Pure helpers behind 主管機關公告: kind wording, counts line, dates. The notices are official
 * information to read, never a signal: nothing here picks a price colour or advice.
 */
import type { RegulatorDailyCounts, RegulatorKind } from "@/lib/api/regulator";

export const DISCLAIMER = "主管機關公告僅供閱讀與計數，不是買賣訊號，也不會用於 AI 分析。";
export const SECTION_SUB = `金管會官方 RSS 的新聞稿、重要公告、裁罰與法令函釋；${DISCLAIMER}`;

/** Display order of the four kinds. */
export const KIND_ORDER: RegulatorKind[] = ["press", "announcement", "penalty", "interpretation"];

export const KIND_LABEL: Record<RegulatorKind, string> = {
  press: "新聞稿",
  announcement: "重要公告",
  penalty: "裁罰",
  interpretation: "法令函釋",
};

/** The server sends its own label; an unknown kind (a newer API) falls back to it or to 公告. */
export function kindLabel(kind: string, serverLabel?: string | null): string {
  return (KIND_LABEL as Record<string, string>)[kind] ?? (serverLabel?.trim() || "公告");
}

/** `2026-12-04` → `12/04`; anything else is shown as it came. */
export function shortDate(day: string | null | undefined): string {
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(day ?? "");
  return match ? `${match[1]}/${match[2]}` : (day ?? "—");
}

/** 「近 7 日：新聞稿 12・重要公告 2・裁罰 1・法令函釋 3」, from the last `days` days of the counts. */
export function countsLine(daily: RegulatorDailyCounts | null | undefined, days = 7): string | null {
  if (!daily || daily.days.length === 0) return null;
  const recent = daily.days.slice(-days);
  const parts = KIND_ORDER.map((kind) => `${KIND_LABEL[kind]} ${recent.reduce((sum, day) => sum + (day[kind] ?? 0), 0)}`);
  return `近 ${recent.length} 日：${parts.join("・")}`;
}

/** Total of the last `days` days, for the card's headline number. */
export function recentTotal(daily: RegulatorDailyCounts | null | undefined, days = 7): number {
  return (daily?.days ?? []).slice(-days).reduce((sum, day) => sum + (day.total ?? 0), 0);
}

/** Why the list may be shorter than expected: history only exists from the first day it was read. */
export function coverageNote(coverageFrom: string | null | undefined): string | null {
  return coverageFrom ? `本系統自 ${coverageFrom} 起收錄，更早的公告不在此列。` : null;
}
