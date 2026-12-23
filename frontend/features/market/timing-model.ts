/** Wording of the 大盤進退場 card. Pure, so the sentences can be tested. */
import type { MarketTiming } from "@/lib/api/types";
import { formatNumber, formatSigned, shortDate } from "@/lib/format";

const pct = (value: number) => `${formatSigned(value, 1)}%`;
const points = (value: number) => `${formatNumber(value, 0)} 點`;

/** "11/03" within the year of the data, "2025/11/03" otherwise. */
const day = (iso: string, asOf: string) =>
  iso.slice(0, 4) === asOf.slice(0, 4) ? shortDate(iso) : iso.replaceAll("-", "/");

export function statusSentence(timing: MarketTiming): string | null {
  const { state, last_switch: last, as_of: asOf } = timing;
  if (state === null || asOf === null) return null;
  const name = state === "holding" ? "持股中" : "空手中";
  if (last === null) {
    return `季線規則：${name}。${timing.history_start?.slice(0, 4)} 年以來還沒有出場過。`;
  }
  const exit = last.action === "exit";
  const verb = exit ? "出場" : "進場";
  if (last.execution_date === null || last.execution_close === null) {
    return `季線規則：剛轉為${exit ? "空手" : "持股"}。${day(last.signal_date, asOf)} 收盤確認${verb}訊號，下一個交易日收盤${exit ? "賣出" : "買進"}。`;
  }
  const since = last.change_since_pct === null ? "" : `，之後指數 ${pct(last.change_since_pct)}`;
  return `季線規則：${name}。${day(last.execution_date, asOf)} 以 ${points(last.execution_close)}${verb}${since}。`;
}

export function conditionSentence(timing: MarketTiming): string | null {
  const { state, threshold, streak_days: streak, days_needed: needed, confirm } = timing;
  if (state === null || threshold === null || streak === null || needed === null) return null;
  const cash = state === "cash";
  const crossed = cash ? threshold.distance_pct > 0 : threshold.distance_pct < 0;
  let gap: string;
  if (crossed) gap = `收盤已在季線${cash ? "上方" : "下方"} ${pct(threshold.distance_pct)}`;
  else gap = `${cash ? "還差" : "距離"} ${pct(threshold.move_needed_pct)}`;
  return `${cash ? "再進場" : "出場"}條件：收盤連續 ${confirm} 日${cash ? "站上" : "跌破"}季線（現在 ${points(threshold.value)}，${gap}）；目前已連續 ${streak} 日，還差 ${needed} 日。`;
}

export function summarySentence(timing: MarketTiming): string | null {
  const { summary, history_start: start } = timing;
  if (summary === null || start === null) return null;
  const since = `${start.slice(0, 4)} 年以來`;
  if (summary.exits === 0) return `${since}還沒有出場過。`;
  const saved =
    summary.average_saved_pct === null ? "" : `（平均省 ${formatNumber(summary.average_saved_pct)}%）`;
  const extra =
    summary.average_extra_pct === null ? "" : `（平均多付 ${formatNumber(summary.average_extra_pct)}%）`;
  const open = summary.open ? "，1 次還沒買回" : "";
  const verdict =
    summary.dearer > summary.cheaper ? "這條規則大多數時候是白忙，它的價值在少數幾次大跌。" : "";
  return `${since}出場 ${summary.exits} 次：${summary.cheaper} 次買回更便宜${saved}，${summary.dearer} 次買回更貴${extra}${open}。${verdict}`;
}
