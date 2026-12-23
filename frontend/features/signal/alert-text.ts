import type { Alert } from "@/lib/api/types";
import {
  formatLots,
  formatNumber,
  formatPct,
  formatSigned,
  formatTwdCompact,
} from "@/lib/format";

/** Plain-language wording for the evidence the alert engines attach to each code. */

type Evidence = Alert["evidence"];

const lots = (shares: number) => formatLots(Math.abs(shares) / 1000);
const times = (value: number) => formatNumber(Math.abs(value), 1);

/** Reads the named fields as numbers; null when any is missing, so no sentence is half-filled. */
function numbers(evidence: Evidence, ...keys: string[]): number[] | null {
  const values = keys.map((key) => evidence[key]);
  return values.every((value) => typeof value === "number") ? (values as number[]) : null;
}

const sentences: Record<string, (evidence: Evidence) => string | null> = {
  abnormal_volume: (e) => {
    const v = numbers(e, "z_score", "volume");
    return v && `最近一個交易日成交 ${lots(v[1])} 張，比近 60 日平均${v[0] >= 0 ? "高" : "低"} ${times(v[0])} 倍標準差。`;
  },
  opening_gap: (e) => {
    const v = numbers(e, "gap_pct", "average_range_pct");
    return v && `開盤價比前一日收盤${v[0] >= 0 ? "高" : "低"} ${times(v[0])}%；近 20 日平均一天的高低價差是 ${times(v[1])}%。`;
  },
  price_volume_divergence: (e) => {
    const v = numbers(e, "volume_ratio");
    return v && `收盤價在近 20 日最高點，成交量卻只有近 20 日均量的 ${formatNumber(v[0], 2)} 倍。`;
  },
  narrow_leadership: (e) => {
    const v = numbers(e, "above_ma20_pct");
    return v && `大盤指數在近 20 日高點，但只有 ${times(v[0])}% 的股票站上 20 日均線。`;
  },
  breadth_breakdown: (e) => {
    const v = numbers(e, "above_ma20_change_pp");
    return v && `站上 20 日均線的股票比例，5 個交易日內減少 ${times(v[0])} 個百分點。`;
  },
  breadth_thrust: (e) => {
    const v = numbers(e, "three_day_advance_ratio_pct", "above_ma20_pct");
    return v && `近 3 日上漲家數平均占漲跌家數的 ${times(v[0])}%，且 ${times(v[1])}% 的股票站上 20 日均線。`;
  },
  institutional_outflow: (e) => {
    const v = numbers(e, "net_flow_z_score", "net_flow");
    return v && `三大法人合計${v[1] < 0 ? "賣超" : "買超"} ${formatTwdCompact(Math.abs(v[1]))}，占成交值的比例比近 60 日平均低 ${times(v[0])} 倍標準差。`;
  },
  leverage_overheat: (e) => {
    const v = numbers(e, "margin_change_z_score", "above_ma20_pct");
    return v && `融資餘額單日變化比近期平均高 ${times(v[0])} 倍標準差，但只有 ${times(v[1])}% 的股票站上 20 日均線。`;
  },
  price_flow_divergence: (e) => {
    const v = numbers(e, "price_return_5d", "foreign_net_5d");
    return v && `近 5 日股價上漲 ${formatPct(v[0])}，外資同期卻賣超 ${lots(v[1])} 張。`;
  },
  branch_buy_concentration: (e) => {
    const v = numbers(e, "ratio");
    return v && `近 5 日買超最多的 5 個分點，淨買進量相當於全部分點買進量的 ${formatPct(v[0])}。`;
  },
  branch_day_trade_activity: (e) => {
    const v = numbers(e, "ratio");
    return v && `近 5 日分點當沖量約占買賣總量的 ${formatPct(v[0])}。`;
  },
};

/** Null when the title already says it all (the flow streaks) or the code is unknown. */
export function alertSentence(alert: Pick<Alert, "code" | "evidence">): string | null {
  return sentences[alert.code]?.(alert.evidence) || null;
}

type Field = [label: string, format?: (value: number) => string];

const plain = (value: number) => value.toLocaleString("zh-TW", { maximumFractionDigits: 4 });
const percent = (value: number) => `${plain(value)}%`;

const fields: Record<string, Field> = {
  z_score: ["偏離平均（標準差倍數）"],
  volume: ["成交量（股）"],
  gap_pct: ["開盤跳空幅度", percent],
  average_range_pct: ["近 20 日平均高低價差", percent],
  volume_ratio: ["成交量相對 20 日均量（倍）"],
  above_ma20_pct: ["站上 20 日均線的股票比例", percent],
  index_close: ["大盤指數收盤"],
  above_ma20_change_pp: ["五日比例變化（百分點）"],
  three_day_advance_ratio_pct: ["近 3 日平均上漲家數比例", percent],
  net_flow_z_score: ["法人淨流量偏離平均（標準差倍數）"],
  net_flow: ["三大法人淨買賣超（元）"],
  margin_change_z_score: ["融資變化偏離平均（標準差倍數）"],
  streak: ["連續日數（負值為賣超）", (value) => formatSigned(value, 0)],
  price_return_5d: ["近 5 日股價報酬", formatPct],
  foreign_net_5d: ["外資 5 日買賣超（股）"],
  ratio: ["占比", formatPct],
};

/** The evidence as labelled rows, for the collapsed details. */
export function alertDetails(evidence: Evidence): { key: string; label: string; value: string }[] {
  return Object.entries(evidence).map(([key, value]) => {
    const [label, format = plain] = fields[key] ?? [key];
    return { key, label, value: typeof value === "number" ? format(value) : value };
  });
}
