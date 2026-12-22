import type { MarketPosition } from "@/lib/api/market-position";
import { formatNumber, formatSigned, shortDate } from "@/lib/format";

const level = (value: number) => formatNumber(value, 0);
const percent = (value: number) => `${formatNumber(Math.abs(value), 1)}%`;

/** MM/DD, with the year when it is not the year of the latest close. */
function dayLabel(iso: string, latest: string): string {
  return iso.slice(0, 4) === latest.slice(0, 4) ? shortDate(iso) : iso.replaceAll("-", "/");
}

/**
 * A 15% bounce inside a larger decline is not called an advance while the close
 * is still under its 60-day average. A 15% dip above that average is a pullback,
 * not a decline.
 */
export function phaseLabel(position: MarketPosition): string | null {
  const { phase, averages } = position;
  if (phase === null) return null;
  const quarter = averages.find((item) => item.window === 60)?.distance_pct ?? null;
  if (phase.direction === "up") {
    return quarter !== null && quarter < 0 ? "跌深反彈" : "上漲段";
  }
  return quarter !== null && quarter > 0 ? "高檔回檔" : "下跌段";
}

/** One plain sentence: which way the market is going and how far it is from the turning points. */
export function positionSentence(position: MarketPosition): string {
  const { latest_date: latest, high, low_since_high: low, phase } = position;
  if (!latest || (!high && !phase)) return "歷史資料還不夠判斷位置。";
  const atHigh = high?.distance_pct === 0;
  const fell = high && `自 ${dayLabel(high.date, latest)} 高點 ${level(high.close)} 回落 ${percent(high.distance_pct)}`;
  const bounced =
    low && (low.rebound_pct === 0 ? "，目前就在這波最低" : `，自 ${dayLabel(low.date, latest)} 低點反彈 ${percent(low.rebound_pct)}`);

  if (phase?.direction === "up") {
    const rose = `${phaseLabel(position)}：自 ${dayLabel(phase.start_date, latest)} 低點 ${level(phase.start_close)} 上漲 ${percent(phase.change_pct)}`;
    if (!high) return `${rose}。`;
    if (atHigh) return `${rose}，收在一年高點。`;
    return `${rose}，距 ${dayLabel(high.date, latest)} 高點 ${level(high.close)} 仍低 ${percent(high.distance_pct)}。`;
  }
  const prefix = phase ? `${phaseLabel(position)}：` : "";
  if (!high) {
    // Only a phase: its start is the high it is falling from.
    return `${prefix}自 ${dayLabel(phase!.start_date, latest)} 高點 ${level(phase!.start_close)} 回落 ${percent(phase!.change_pct)}。`;
  }
  return atHigh ? `${prefix}收在一年高點 ${level(high.close)}。` : `${prefix}${fell}${bounced ?? ""}。`;
}

export type AverageMark = {
  window: number;
  label: string;
  state: string;
  distance: string;
  tone: "up" | "down" | "flat";
};

/** Above / below each moving average; "—" when the history is too short. */
export function averageMarks(position: MarketPosition): AverageMark[] {
  return position.averages.map(({ window, distance_pct: distance }) => {
    const base = { window, label: `${window} 日線` };
    if (distance === null) return { ...base, state: "資料不足", distance: "—", tone: "flat" };
    const tone = distance > 0 ? "up" : distance < 0 ? "down" : "flat";
    const state = distance > 0 ? "站上" : distance < 0 ? "跌破" : "持平";
    return { ...base, state, distance: `${formatSigned(distance, 1)}%`, tone };
  });
}
