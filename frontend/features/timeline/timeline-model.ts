// Pure helpers of the 公告與報導時間軸 block: wording, time formatting and what to show.
import type { GroupPrice, PriceWindow, TimelineEntry, TimelineGroup, TimelineLabel } from "@/lib/api/timeline";
import { formatSigned } from "@/lib/format";

/** Groups shown before "顯示更多". */
export const COLLAPSED_GROUPS = 6;
/** Groups added by each "顯示更多". */
export const MORE_STEP = 10;

export const LABEL_TEXT: Record<TimelineLabel, string> = {
  media_first: "先見報",
  official_first: "先公告",
  simultaneous: "同時",
  clarification: "澄清媒體報導",
  same_day: "同日",
};

/** Shown with every timeline: why a report before an announcement proves nothing about who knew what. */
export const CAVEAT_NOTE =
  "月營收、法說會這類預定公布的事項常有預告報導，澄清公告本來就是回應媒體報導；標題比對只能看出兩則談同一件事，看不出誰先知道什麼。";

const TAIPEI = "Asia/Taipei";

/** "12/03 17:44" in Taipei time; "—" for a missing or invalid instant. */
export function formatMoment(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: TAIPEI,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const pick = (type: string) => parts.find((part) => part.type === type)?.value ?? "";
  return `${pick("month")}/${pick("day")} ${pick("hour")}:${pick("minute")}`;
}

/** "2026-12-04" -> "12/04". */
export function formatSession(session: string | null | undefined): string {
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(session ?? "");
  return match ? `${match[1]}/${match[2]}` : "—";
}

/** A span of hours as people say it: "不到 1 小時", "30 小時", "2.5 天". */
export function formatSpan(hours: number): string {
  const size = Math.abs(hours);
  if (size < 1) return "不到 1 小時";
  if (size < 48) return `${Math.round(size * 10) / 10} 小時`.replace(/\.0 /, " ");
  return `${Math.round((size / 24) * 10) / 10} 天`;
}

/** The sentence under a linked group's label: how far apart the first report and the announcement were. */
export function leadSentence(group: Pick<TimelineGroup, "label" | "lead_hours" | "approximate">): string | null {
  if (group.label === "clarification") return "這則公告是在回應媒體報導，報導在前是預期中的事";
  if (group.label === "same_day") return "報導只標了日期，與公告同一天，無法判斷先後";
  if (!group.label || group.lead_hours === null) return null;
  const about = group.approximate ? "約" : "";
  if (group.label === "simultaneous") return "報導與公告相差一小時內";
  const span = `${about}${formatSpan(group.lead_hours)}`;
  return group.label === "media_first" ? `第一則連結到的報導早於公告 ${span}` : `第一則連結到的報導晚於公告 ${span}`;
}

/** Text for the median lead in the summary line. */
export function medianSentence(hours: number | null): string | null {
  if (hours === null) return null;
  if (Math.abs(hours) < 1) return "第一則報導和公告大約同時";
  return hours > 0 ? `中位數：第一則報導早於公告 ${formatSpan(hours)}` : `中位數：第一則報導晚於公告 ${formatSpan(hours)}`;
}

export const toneClass = (value: number | null | undefined): string =>
  value === null || value === undefined || value === 0 ? "" : value > 0 ? "text-up" : "text-down";

export type PriceLine = { key: "day" | "before" | "after"; label: string; text: string; tone: string };

function windowText(window: PriceWindow, label: string): string {
  if (window.sessions === 0 || window.stock_pct === null || window.excess_pct === null) {
    return window.expected > 0 && label.startsWith("後") ? "後續的交易日還沒有資料" : "沒有資料";
  }
  const partial = window.sessions < window.expected ? `（只有 ${window.sessions} 個交易日）` : "";
  return `${formatSigned(window.stock_pct, 2)}%，比大盤${window.excess_pct >= 0 ? "多" : "少"} ${Math.abs(window.excess_pct).toFixed(2)} 個百分點${partial}`;
}

/** The price lines beside a group: the day's move, 3 sessions before and 5 after, against the market average. */
export function priceLines(price: GroupPrice | null | undefined): PriceLine[] {
  if (!price) return [];
  const day: PriceLine = {
    key: "day",
    label: `${formatSession(price.session)} 當日`,
    text:
      price.session_return_pct === null
        ? price.closed
          ? "這天休市"
          : "這個交易日還沒有價格"
        : `${formatSigned(price.session_return_pct, 2)}%${price.market_session_pct === null ? "" : `（大盤 ${formatSigned(price.market_session_pct, 2)}%）`}`,
    tone: toneClass(price.session_return_pct),
  };
  return [
    day,
    { key: "before", label: "前 3 個交易日", text: windowText(price.before, "前"), tone: toneClass(price.before.excess_pct) },
    { key: "after", label: "後 5 個交易日", text: windowText(price.after, "後"), tone: toneClass(price.after.excess_pct) },
  ];
}

export const BASIS_NOTE: Record<TimelineEntry["time_basis"], string | null> = {
  announced: null,
  published: null,
  first_seen: "媒體標示的發佈時間不可信，改用本系統首次看到的時間",
};

/** How an entry's time should be annotated, or null when the time is the plain one. */
export function basisNote(entry: TimelineEntry): string | null {
  if (entry.event_kind === "ex_rights") return "除權息預告沒有公告時間，以本系統首次看到的時間為準";
  if (entry.date_only) return "媒體只標了日期，沒有時間";
  if (entry.approximate) return "媒體標示的發佈時間比本系統收錄時間早很多，時間僅供參考";
  return BASIS_NOTE[entry.time_basis];
}

export const POLARITY_TEXT: Record<string, string> = { positive: "偏正面", negative: "偏負面", neutral: "中性" };
export const CATEGORY_TEXT: Record<string, string> = {
  buyback: "庫藏股",
  dividend: "股利",
  capital_increase: "籌資",
  m_and_a: "併購",
  litigation: "訴訟",
  executive_change: "人事異動",
  guidance: "財測",
  major_contract: "重大合約",
  clarification: "澄清",
  other: "其他",
};

/** The groups shown: the newest `shown` of the ones loaded. */
export function visibleGroups<T>(groups: T[], shown: number): T[] {
  return groups.slice(0, Math.max(0, shown));
}

/** What "顯示更多" does: how many more groups, or null when everything loaded is shown and nothing is left. */
export function moreStep(loaded: number, total: number, shown: number): { more: number; needsFetch: boolean } | null {
  if (shown < loaded) return { more: Math.min(MORE_STEP, loaded - shown), needsFetch: false };
  if (loaded < total) return { more: Math.min(MORE_STEP, total - loaded), needsFetch: true };
  return null;
}
