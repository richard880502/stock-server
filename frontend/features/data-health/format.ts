// Labels and small helpers shared by the data-health (資料健康狀態) components.
import type { CellStatus, HealthLevel, SourceHealth } from "@/lib/api/data-health";

export const STATUS_LABEL: Record<CellStatus, string> = {
  complete: "已收齊",
  partial: "只收到一部分",
  missing: "沒收到",
  not_expected: "不需要（假日或未到期）",
  pending: "還在等（今天稍晚）",
  disabled: "已停用",
};

/** One character per status, so the grid reads without colour. */
export const STATUS_MARK: Record<CellStatus, string> = {
  complete: "✓",
  partial: "△",
  missing: "✕",
  not_expected: "·",
  pending: "…",
  disabled: "−",
};

export const STATUS_ORDER: CellStatus[] = ["complete", "partial", "missing", "pending", "not_expected", "disabled"];

export const LEVEL_LABEL: Record<HealthLevel, string> = { ok: "正常", watch: "留意", alert: "異常" };

/** "2026-12-04" -> "12/04" */
export function shortDay(day: string): string {
  return `${day.slice(5, 7)}/${day.slice(8, 10)}`;
}

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];

export function weekday(day: string): string {
  return WEEKDAYS[new Date(`${day}T00:00:00Z`).getUTCDay()];
}

/** Text alternative of one grid cell. */
export function cellLabel(name: string, day: string, status: CellStatus, count: number): string {
  const rows = status === "complete" || status === "partial" ? `，${count.toLocaleString("zh-TW")} 筆` : "";
  return `${name}，${day}（週${weekday(day)}）：${STATUS_LABEL[status]}${rows}`;
}

/** How fresh a dataset is, in words. */
export function ageText(
  age: number | null,
  latest: string | null,
  unit: "session" | "period" = "session",
): string {
  if (latest === null) return "還沒有資料";
  if (unit === "period") return age === null || age <= 0 ? "" : `落後 ${age} 期`;
  if (age === null || age <= 0) return "最新";
  return `落後 ${age} 個交易日`;
}

/** The one line listing inferred market closures, or "" when there are none. */
export function closuresText(days: string[]): string {
  return days.length === 0 ? "" : `推定休市：${days.map(shortDay).join("、")}`;
}

/** Count with thousands separators, or a dash. */
export function formatCount(value: number | null): string {
  return value === null ? "—" : value.toLocaleString("zh-TW");
}

/** Short Taipei clock of an ISO instant, e.g. "12/06 01:50". */
export function formatMoment(iso: string | null): string {
  if (iso === null) return "—";
  const parts = new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso));
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? "";
  return `${get("month")}/${get("day")} ${get("hour")}:${get("minute")}`;
}

/** Dash when the figure is not recorded, else the number. */
export function figure(value: number | null): string {
  return value === null ? "—" : value.toLocaleString("zh-TW");
}

/** The day columns that carry any figure for a source (the table shows only those). */
export function recordedDays(source: SourceHealth): SourceHealth["days"] {
  return source.days.filter(
    (d) => d.requests !== null || d.records !== null || d.blocked !== null || d.errors !== null,
  );
}
