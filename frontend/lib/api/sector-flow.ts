// Weekly money flow per industry group (跨週族群資金流向).
// The JSON mirrors src/quant_signal/domain/sector_flow.py. Ratios are fractions (0.05 = 5%),
// returns are percentages (1.5 = 1.5%), NT$ values are in dollars, null means "not published".
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type FlowSignal = "accumulating" | "distributing";

export type SectorFlowRules = {
  min_weeks: number;
  streak_ratio: number;
  run_up_limit_pct: number;
  list_size: number;
};

export type SectorFlowWeekInfo = {
  week_start: string;
  last_session: string;
  sessions: number;
  /** The week is still running: shown, but left out of every count and ranking. */
  partial: boolean;
  market_turnover_value: number;
  unclassified_share: number;
};

export type SectorFlowCell = {
  week_start: string;
  stock_count: number;
  turnover_value: number;
  turnover_share: number;
  turnover_share_change: number | null;
  foreign_net_value: number | null;
  trust_net_value: number | null;
  dealer_net_value: number | null;
  total_net_value: number | null;
  net_share_of_turnover: number | null;
  return_equal_pct: number | null;
  return_weighted_pct: number | null;
};

export type SectorFlowGroup = {
  code: string;
  name: string;
  stock_count: number;
  cells: SectorFlowCell[];
  known_weeks: number;
  buy_weeks: number;
  sell_weeks: number;
  /** > 0 consecutive buying weeks, < 0 selling weeks, ending at the newest complete week. */
  streak: number;
  cumulative_net_value: number | null;
  cumulative_net_share: number | null;
  share_change: number | null;
  run_up_pct: number | null;
  score: number | null;
  rank: number | null;
  signal: FlowSignal | null;
  /** Percentage points; null while fewer than two weekly observations exist. */
  large_holder_change_pts: number | null;
  large_holder_stocks: number;
};

export type SectorFlowHolderCoverage = {
  weeks_available: number;
  weeks_needed: number;
  first_date: string | null;
  last_date: string | null;
  ready: boolean;
};

export type SectorFlowOverview = {
  as_of: string | null;
  weeks_requested: number;
  data_through: string | null;
  classification_ready: boolean;
  backfill_pending: boolean;
  weeks: SectorFlowWeekInfo[];
  groups: SectorFlowGroup[];
  inflow_codes: string[];
  outflow_codes: string[];
  holders: SectorFlowHolderCoverage;
  rules: SectorFlowRules;
};

export type SectorFlowStock = {
  symbol: string;
  name: string;
  market: string;
  close: number;
  net_value: number;
  net_share_of_turnover: number | null;
  window_return_pct: number | null;
  turnover_value: number;
};

export type SectorFlowDetail = {
  as_of: string | null;
  weeks_requested: number;
  data_through: string | null;
  backfill_pending: boolean;
  weeks: SectorFlowWeekInfo[];
  group: SectorFlowGroup | null;
  top_buyers: SectorFlowStock[];
  top_sellers: SectorFlowStock[];
  holders: SectorFlowHolderCoverage;
  rules: SectorFlowRules;
};

export const FLOW_WEEK_OPTIONS = [8, 12, 26] as const;

type Query = { weeks: number; asOf?: string | null };

function params(query: Query): URLSearchParams {
  const search = new URLSearchParams({ weeks: String(query.weeks) });
  if (query.asOf) search.set("as_of", query.asOf);
  return search;
}

export function getSectorFlows(query: Query, init?: Init): Promise<SectorFlowOverview> {
  return fetchJson<SectorFlowOverview>(apiUrl(`/api/v1/market/sector-flows?${params(query)}`), init);
}

export function getSectorFlowDetail(
  query: Query & { code: string },
  init?: Init,
): Promise<SectorFlowDetail> {
  const path = `/api/v1/market/sector-flows/${encodeURIComponent(query.code)}`;
  return fetchJson<SectorFlowDetail>(apiUrl(`${path}?${params(query)}`), init);
}
