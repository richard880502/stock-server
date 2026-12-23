// AI advice review (AI 成績單): stored AI advice and what the stock did afterwards.
// The JSON mirrors src/quant_signal/domain/advice.py. Returns are percentages (1.5 = 1.5%),
// rates are ratios (0.6 = 60%).
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type AdviceKind = "guide" | "debate" | "proposal";
export type AdviceStance = "bullish" | "neutral" | "cautious" | "bearish";
export type ReviewHorizon = 5 | 20 | 60;
export const REVIEW_HORIZONS: ReviewHorizon[] = [5, 20, 60];

export type AdviceOutcome = {
  advice_id: string;
  horizon: number;
  /** false: the window is still open and the figures are running. */
  final: boolean;
  sessions: number;
  entry_date: string;
  entry_close: number;
  last_date: string;
  last_close: number;
  return_pct: number;
  benchmark_return_pct: number | null;
  excess_pct: number | null;
  max_gain_pct: number;
  max_drawdown_pct: number;
  /** null: the advice gave no stop / target. */
  hit_stop: boolean | null;
  hit_target: boolean | null;
  first_hit: "stop" | "target" | "both" | null;
  hit_date: string | null;
  corporate_action: boolean;
  evaluated_at: string;
};

export type ReviewGroup = {
  key: string;
  count: number;
  directional: number;
  hits: number;
  hit_rate: number | null;
  /** Rates and averages are null below the summary's `min_samples`. */
  bullish: number;
  /** The stock's own return after bullish advice, not signed by the stance. */
  bullish_avg_return_pct: number | null;
  /** Bearish or cautious advice. */
  bearish: number;
  bearish_avg_return_pct: number | null;
  /** Directional outcomes that have an index return: the samples behind the average below. */
  directional_excess_count: number;
  avg_directional_excess_pct: number | null;
  /** Outcomes where both the AI and the quant signal took a side. */
  paired: number;
  paired_hits: number;
  paired_hit_rate: number | null;
  signal_hits: number;
  signal_hit_rate: number | null;
  with_levels: number;
  target_first: number;
  stop_first: number;
};

export type ReviewSummary = {
  horizon: number;
  days: number;
  total_records: number;
  scored: number;
  pending: number;
  excluded: number;
  min_samples: number;
  overall: ReviewGroup;
  by_kind: ReviewGroup[];
  by_prompt_version: ReviewGroup[];
  by_regime: ReviewGroup[];
  by_stance: ReviewGroup[];
};

export type ReviewRecord = {
  id: string;
  kind: AdviceKind;
  channel: "web" | "mcp";
  symbol: string;
  name: string;
  as_of: string;
  created_at: string;
  model: string;
  prompt_version: string;
  stance: AdviceStance | null;
  headline: string;
  stop_loss: number | null;
  take_profit: number | null;
  horizon_days: number | null;
  confidence: string | null;
  signal_action: string | null;
  regime: string | null;
  reference_close: number | null;
  backdated: boolean;
  data_sufficient: boolean;
  outcomes: AdviceOutcome[];
};

export type ReviewRecordDetail = ReviewRecord & {
  judge_model: string | null;
  entry_price: number | null;
  signal_score: number | null;
  text: string;
  evidence: Record<string, unknown> | null;
};

export type ReviewRecordPage = { items: ReviewRecord[]; total: number };

const base = "/api/v1/ai-review";

export function getReviewSummary(
  query: { horizon: ReviewHorizon; days?: number; kind?: AdviceKind | null },
  init?: Init,
): Promise<ReviewSummary> {
  const params = new URLSearchParams({ horizon: String(query.horizon) });
  if (query.days) params.set("days", String(query.days));
  if (query.kind) params.set("kind", query.kind);
  return fetchJson<ReviewSummary>(apiUrl(`${base}/summary?${params}`), init);
}

export function getReviewRecords(
  query: { kind?: AdviceKind | null; symbol?: string | null; limit: number; offset: number },
  init?: Init,
): Promise<ReviewRecordPage> {
  const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
  if (query.kind) params.set("kind", query.kind);
  if (query.symbol) params.set("symbol", query.symbol);
  return fetchJson<ReviewRecordPage>(apiUrl(`${base}/records?${params}`), init);
}

export const getReviewRecord = (id: string, init?: Init) =>
  fetchJson<ReviewRecordDetail>(apiUrl(`${base}/records/${encodeURIComponent(id)}`), init);
