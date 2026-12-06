// Daily holdings review (每日持股檢視): GET /api/v1/paper/accounts/{id}/review.
// The JSON mirrors src/quant_signal/domain/paper_review.py. Money is integer NT$, prices are
// numbers, percentages are in percent (1.38 = 1.38%). Read only: it never places an order.
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type ReviewSeverity = "action" | "watch" | "info";
export type ReviewAlertKind =
  | "stop_loss"
  | "take_profit"
  | "no_stop"
  | "signal_turn"
  | "flow_reversal"
  | "ex_date"
  | "risk_flag"
  | "concentration";

export type ReviewAlert = {
  kind: ReviewAlertKind;
  severity: ReviewSeverity;
  /** One plain sentence, already written for the reader. */
  message: string;
  /** The stock page, e.g. /stock/2330.TW. */
  link: string;
};

export type ReviewSignal = {
  action: string;
  score: number;
  open_action: string | null;
  open_score: number | null;
};

export type ReviewPosition = {
  symbol: string;
  name: string;
  shares: number;
  lots: number;
  odd_shares: number;
  avg_cost: number;
  /** null: no stored close; the money figures then use the average cost. */
  close: number | null;
  close_date: string | null;
  market_value: number;
  unrealized_pnl: number;
  unrealized_pct: number | null;
  weight_pct: number;
  opened_on: string | null;
  stop_loss: number | null;
  take_profit: number | null;
  /** (stop - close) / close in percent; negative below the close. */
  stop_distance_pct: number | null;
  target_distance_pct: number | null;
  /** null: the stock has no stored daily history to compute a signal from. */
  signal: ReviewSignal | null;
  /** The most urgent alert; null when there are none. */
  severity: ReviewSeverity | null;
  alerts: ReviewAlert[];
  link: string;
};

export type ReviewSummary = {
  positions: number;
  action: number;
  watch: number;
  info: number;
  quiet: number;
  text: string;
};

export type HoldingsReview = {
  account_id: string;
  /** The session reviewed: the latest stored session on or before the request. */
  as_of: string;
  requested_as_of: string | null;
  equity: number;
  cash: number;
  summary: ReviewSummary;
  /** Most urgent first. */
  positions: ReviewPosition[];
  thresholds: {
    near_band_pct: number;
    concentration_watch_pct: number;
    concentration_action_pct: number;
    ex_date_sessions: number;
    ex_date_watch_sessions: number;
    flow_short_sessions: number;
    flow_long_sessions: number;
    flow_min_volume_pct: number;
  };
  notes: string[];
};

export const getHoldingsReview = (accountId: string, init?: Init, asOf?: string) =>
  fetchJson<HoldingsReview>(
    apiUrl(
      `/api/v1/paper/accounts/${encodeURIComponent(accountId)}/review${
        asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""
      }`,
    ),
    init,
  );
