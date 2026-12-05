import type {
  FlowSignal,
  SectorFlowCell,
  SectorFlowGroup,
  SectorFlowHolderCoverage,
  SectorFlowRules,
  SectorFlowWeekInfo,
} from "@/lib/api/sector-flow";
import { formatSigned, formatSignedYi, shortDate } from "@/lib/format";

export type FlowMetric = "net_share" | "turnover_share" | "return";

export const FLOW_METRICS: { value: FlowMetric; label: string }[] = [
  { value: "net_share", label: "法人買賣超占成交" },
  { value: "turnover_share", label: "成交比重" },
  { value: "return", label: "漲跌幅" },
];

/** The number printed in a cell. */
export function cellValue(cell: SectorFlowCell, metric: FlowMetric): number | null {
  if (cell.stock_count === 0) return null;
  switch (metric) {
    case "net_share":
      return cell.net_share_of_turnover === null ? null : cell.net_share_of_turnover * 100;
    case "turnover_share":
      return cell.turnover_share * 100;
    case "return":
      return cell.return_equal_pct;
  }
}

/**
 * The number that picks the colour. For the turnover share it is the change from the week
 * before (a share is always positive, so its own value has no direction); the others colour
 * by their own sign.
 */
export function colourValue(cell: SectorFlowCell, metric: FlowMetric): number | null {
  if (cell.stock_count === 0) return null;
  switch (metric) {
    case "net_share":
      return cell.net_share_of_turnover === null ? null : cell.net_share_of_turnover * 100;
    case "turnover_share":
      return cell.turnover_share_change === null ? null : cell.turnover_share_change * 100;
    case "return":
      return cell.return_equal_pct;
  }
}

/** Share of the cells the colour saturates at: the 90th percentile of |value|, so one outlier cannot wash out the rest. */
export function colourScale(groups: SectorFlowGroup[], metric: FlowMetric): number {
  const values: number[] = [];
  for (const group of groups) {
    for (const cell of group.cells) {
      const value = colourValue(cell, metric);
      if (value !== null) values.push(Math.abs(value));
    }
  }
  if (values.length === 0) return 1;
  values.sort((a, b) => a - b);
  const scale = values[Math.min(values.length - 1, Math.floor(values.length * 0.9))];
  return scale > 0 ? scale : 1;
}

export type CellTone = { direction: "up" | "down" | "flat" | "none"; strength: number };

export function cellTone(value: number | null, scale: number): CellTone {
  if (value === null) return { direction: "none", strength: 0 };
  if (value === 0) return { direction: "flat", strength: 0 };
  return { direction: value > 0 ? "up" : "down", strength: Math.min(1, Math.abs(value) / scale) };
}

/** Background for a cell: red for up, green for down, deeper with strength (never the only cue: the sign is printed). */
export function cellBackground(tone: CellTone): string | undefined {
  if (tone.direction !== "up" && tone.direction !== "down") return undefined;
  const percent = Math.round(10 + tone.strength * 55);
  return `color-mix(in srgb, var(--${tone.direction}) ${percent}%, transparent)`;
}

export function cellText(cell: SectorFlowCell, metric: FlowMetric): string {
  const value = cellValue(cell, metric);
  if (value === null) return cell.stock_count === 0 ? "" : "—";
  if (metric === "turnover_share") return `${value.toFixed(1)}%`;
  return `${formatSigned(value, 1)}%`;
}

export function weekLabel(week: SectorFlowWeekInfo): string {
  return shortDate(week.week_start);
}

export function weekTitle(week: SectorFlowWeekInfo): string {
  const range = `${shortDate(week.week_start)}–${shortDate(week.last_session)}`;
  return `${range}，${week.sessions} 個交易日${week.partial ? "，本週進行中" : ""}`;
}

/** 億 with one decimal below 100 億, none above, so small groups do not all read +0 or +1. */
export const yiDigits = (value: number) => (Math.abs(value) < 1e10 ? 1 : 0);

const yi = (value: number | null) => (value === null ? "未公布" : `${formatSignedYi(value)} 億`);

/** The text alternative of one cell: every number the colour stands for, in words. */
export function cellLabel(
  group: SectorFlowGroup,
  cell: SectorFlowCell,
  week: SectorFlowWeekInfo,
): string {
  if (cell.stock_count === 0) return `${group.name}，${weekTitle(week)}：沒有資料`;
  const share =
    cell.net_share_of_turnover === null ? "未公布" : `${formatSigned(cell.net_share_of_turnover * 100, 1)}%`;
  const change =
    cell.turnover_share_change === null
      ? ""
      : `（較前一週 ${formatSigned(cell.turnover_share_change * 100, 2)} 個百分點）`;
  const ret = cell.return_equal_pct === null ? "—" : `${formatSigned(cell.return_equal_pct, 1)}%`;
  return (
    `${group.name}，${weekTitle(week)}：法人買賣超 ${yi(cell.total_net_value)}，占成交 ${share}；` +
    `成交比重 ${(cell.turnover_share * 100).toFixed(1)}%${change}；漲跌 ${ret}`
  );
}

export function streakLabel(streak: number): string {
  if (streak > 0) return `連續買超 ${streak} 週`;
  if (streak < 0) return `連續賣超 ${-streak} 週`;
  return "本週持平或無資料";
}

export const SIGNALS: Record<FlowSignal, { label: string; hint: string }> = {
  accumulating: { label: "悄悄布局", hint: "法人多數週買超、成交比重上升，股價還沒大漲" },
  distributing: { label: "出貨跡象", hint: "法人多數週賣超，但股價已經漲了一段" },
};

export function ruleLines(rules: SectorFlowRules): string[] {
  const ratio = Math.round(rules.streak_ratio * 100);
  return [
    `只計算已完成的週；本週還沒結束時只顯示、不列入統計。法人合計為正的週算「買超週」、為負的算「賣超週」。`,
    `排名分數 ＝（買超週數 − 賣超週數）÷ 有資料的週數，至少有 ${rules.min_weeks} 週資料才排名；分數相同時，看累計買賣超占成交的比重。`,
    `「悄悄布局」：${ratio}% 以上的週是買超週、成交比重從第一週到最後一週上升，而且這段期間股價漲幅不到 ${rules.run_up_limit_pct}%。`,
    `「出貨跡象」：${ratio}% 以上的週是賣超週，但這段期間股價已漲 ${rules.run_up_limit_pct}% 以上。`,
  ];
}

/** Large-holder column: a number only when two weekly observations exist, otherwise why not. */
export function holderText(group: SectorFlowGroup, coverage: SectorFlowHolderCoverage): string {
  if (!coverage.ready) return "累積中";
  if (group.large_holder_change_pts === null) return "—";
  return `${formatSigned(group.large_holder_change_pts, 2)} 點`;
}

export function holderNote(coverage: SectorFlowHolderCoverage): string | null {
  if (coverage.ready) {
    const span =
      coverage.first_date && coverage.last_date
        ? `（${shortDate(coverage.first_date)} 到 ${shortDate(coverage.last_date)}，共 ${coverage.weeks_available} 週資料）`
        : "";
    return `大戶持股變化是持股超過 400 張的股東占比，在這段期間的增減（百分點），依市值加權${span}。集保每週公布一次，歷史還不長，資料不足時不會顯示成 0。`;
  }
  return `大戶持股變化還在累積資料：集保每週公布一次，目前只有 ${coverage.weeks_available} 週，至少要 ${coverage.weeks_needed} 週才能算出增減。`;
}
