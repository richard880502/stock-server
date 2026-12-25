// Paper-trading performance report (績效報表). The JSON mirrors
// src/quant_signal/domain/paper_performance.py. Percentages are in percent (1.5 = 1.5%);
// win_rate is a ratio (0.6 = 60%); loss figures are negative; money is NT$.
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type PerformanceWindow = "all" | "1m" | "3m" | "ytd";
export type TradeOrigin = "ai" | "manual" | "mixed" | "playbook";

export type PerformancePoint = {
  date: string;
  equity: number;
  /** Time-weighted index of the account, 100 at the first point (deposits are not gains). */
  account_index: number;
  /** 加權指數 rebased to 100 at its first close in the window; null where it has no close. */
  benchmark_index: number | null;
  net_transfer: number;
  /** <= 0: the account's distance below its running peak. */
  drawdown_pct: number;
  /** The first point: the close before the window, where both indexes are 100. */
  base?: boolean;
};

export type DrawdownInfo = {
  depth_pct: number;
  peak_date: string | null;
  trough_date: string | null;
  recovered: boolean;
  recovered_date: string | null;
  current_pct: number;
};

export type ClosedTrade = {
  symbol: string;
  opened_on: string;
  closed_on: string;
  holding_days: number;
  cost: number;
  trading_pnl: number;
  dividends: number;
  pnl: number;
  pnl_pct: number | null;
  origin: TradeOrigin;
};

export type TradeStats = {
  count: number;
  wins: number;
  losses: number;
  flats: number;
  win_rate: number | null;
  avg_win: number | null;
  avg_loss: number | null;
  avg_win_pct: number | null;
  avg_loss_pct: number | null;
  payoff_ratio: number | null;
  /** null while there is no losing trade. */
  profit_factor: number | null;
  expectancy: number | null;
  expectancy_pct: number | null;
  avg_holding_days: number | null;
  total_pnl: number;
  best: ClosedTrade | null;
  worst: ClosedTrade | null;
};

export type HistogramBucket = {
  /** percent, inclusive; null = open below */
  lo: number | null;
  /** percent, exclusive; null = open above */
  hi: number | null;
  count: number;
};

export type PerformanceReport = {
  account_id: string;
  window: PerformanceWindow;
  since: string | null;
  as_of: string;
  sample: {
    closed_trades: number;
    equity_days: number;
    min_trades: number;
    min_days: number;
    enough_trades: boolean;
    enough_days: boolean;
    open_positions: number;
  };
  returns: {
    /** First trading day of the window; `base_date` (the day before) is where both indexes are 100. */
    start: string | null;
    end: string | null;
    base_date: string | null;
    /** Time-weighted, base close to `end`; the account header's total return for window "all". */
    account_return_pct: number | null;
    /** The next four cover the SAME period: the base through `compared_through`. */
    compared_from: string | null;
    compared_through: string | null;
    compared_account_return_pct: number | null;
    benchmark_return_pct: number | null;
    excess_pct: number | null;
    /** Plain note when the index is missing for part of the window. */
    benchmark_note: string | null;
    account_drawdown: DrawdownInfo | null;
    benchmark_drawdown: DrawdownInfo | null;
  };
  points: PerformancePoint[];
  trades: TradeStats;
  /** `playbook` (規則) is absent on an API older than 規則追蹤. */
  by_origin: { ai: TradeStats; manual: TradeStats; mixed: TradeStats; playbook?: TradeStats };
  histogram: HistogramBucket[];
  recent_trades: ClosedTrade[];
  insights: { code: string; text: string }[];
  /** How the figures are windowed, in plain words. */
  notes: string[];
};

export const getPerformance = (id: string, window: PerformanceWindow, init?: Init) =>
  fetchJson<PerformanceReport>(
    apiUrl(`/api/v1/paper/accounts/${encodeURIComponent(id)}/performance?window=${window}`),
    init,
  );
