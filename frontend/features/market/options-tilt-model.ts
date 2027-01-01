/** Wording of the 外資選擇權偏多或偏空 card. Pure, so the sentences can be tested. */
import type { OptionsTilt } from "@/lib/api/types";
import { formatSigned } from "@/lib/format";

/** The day live tracking begins; shown until the backend reports a record. */
const TRACKING_FROM = "2027-01-04";

const pct = (value: number) => `${formatSigned(value, 1)}%`;

export const stateName = (state: "bullish" | "bearish") => (state === "bullish" ? "偏多" : "偏空");

export function notReadySentence(tilt: OptionsTilt): string {
  return tilt.sessions_needed > 0
    ? `歷史資料還在回補，還差 ${tilt.sessions_needed} 個交易日才有讀數。`
    : "資料更新中，收盤後再看。";
}

export function stateSentence(tilt: OptionsTilt): string | null {
  const { state, since, sessions_in_state: sessions } = tilt;
  if (state === null) return null;
  const duration = since === null || sessions === null ? "" : `，從 ${since} 起已 ${sessions} 個交易日`;
  return `外資的選擇權部位${stateName(state)}${duration}。`;
}

export function methodSentence(tilt: OptionsTilt): string {
  return `算法：外資在臺指選擇權的買權淨額減賣權淨額（金額），跟自己最近 ${tilt.window} 個交易日的平均比；高於平均算偏多，低於算偏空。`;
}

export function trackingSentence(tilt: OptionsTilt): string {
  const { tracking } = tilt;
  if (tracking === null) return `上線追蹤從 ${TRACKING_FROM} 開始累積，之後才有實際成績。`;
  return `上線追蹤（${tracking.start} 起，${tracking.sessions} 個交易日）：照指標做 ${pct(tracking.rule_return_pct)}，一直抱著 ${pct(tracking.buy_and_hold_return_pct)}。`;
}
