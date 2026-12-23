// Types of the strategy lab API (/api/v1/strategy-lab/*). They mirror
// src/quant_signal/domain/strategy_lab.py field for field. Percent values are percent.
import type { StudyCurve } from "@/lib/api/types";

export type StrategyStatus = "rejected" | "queued" | "running" | "done" | "failed";
export type StrategySource = "ai" | "manual";
export type VerdictLevel = "pass" | "weak" | "fail" | "insufficient";

export type StrategyFilter = {
  key: string;
  label: string;
  unit: string;
  min: number | null;
  max: number | null;
  equals: boolean | null;
};

/** Which stocks the list is picked from; "tech" is defined by industry on the server. */
export type StrategyUniverse = "all" | "tech" | "non_tech";

/** Hold the list only while the market closed above its `window`-session average `confirm` days running. */
export type MarketFilter = {
  kind: "index_above_ma";
  window: number;
  confirm: number;
  /** The list held while the filter is off; missing or null means cash. */
  otherwise?: DefensiveRule | null;
};

export type DefensiveRule = {
  filters: StrategyFilter[];
  sort: string;
  sort_label: string;
  order: "desc" | "asc";
  top_n: number;
  universe: StrategyUniverse;
};

export type StrategySpec = {
  name: string;
  filters: StrategyFilter[];
  sort: string;
  sort_label: string;
  order: "desc" | "asc";
  top_n: number;
  hold_sessions: number;
  rationale: string;
  fingerprint: string;
  universe?: StrategyUniverse;
  /** Official industries the list is limited to; missing or empty means any. */
  industries?: string[];
  market_filter?: MarketFilter | null;
};

export type StrategyHorizon = {
  horizon: number;
  dates: number;
  avg_count: number;
  raw_return_pct: number;
  excess_pct: number;
  median_excess_pct: number;
  win_share: number;
  excess_early_pct: number | null;
  excess_late_pct: number | null;
  worst_excess_pct: number;
  down_market_dates: number;
  excess_down_market_pct: number | null;
  raw_down_market_pct: number | null;
};

export type StrategyPick = { symbol: string; name: string };

/** A metric of the strategy that only has data from `first_day` on, so the test starts there. */
export type StrategyLimit = { key: string; label: string; first_day: string };

/** One rising or falling stretch of the market inside the backtest window. */
export type MarketPhase = {
  direction: "up" | "down";
  start: string;
  end: string;
  market_return_pct: number;
  strategy_return_pct: number;
  excess_pct: number;
  /** Lowest and highest among the starting weeks; missing on runs stored before averaging. */
  strategy_min_pct?: number | null;
  strategy_max_pct?: number | null;
};

export type MarketTiming = {
  latest_invested: boolean;
  /** Averages over the starting weeks. */
  exits?: number | null;
  reentries?: number | null;
  cash_share?: number | null;
  /** Only on runs stored when the filter was read on rebalance dates alone. */
  periods?: number | null;
  cash_periods?: number | null;
};

/** The strategy started `offset` weeks later, over the same sessions as the others. */
export type OffsetResult = {
  offset: number;
  first_trade: string;
  total_return_pct: number;
  benchmark_return_pct: number;
  excess_return_pct: number;
  max_drawdown_pct: number;
  exits: number;
  reentries: number;
  cash_share: number;
};

export type StrategyResult = {
  panel_version: string;
  as_of: string;
  first_day: string;
  last_day: string;
  sample_dates: number;
  /** Sample dates in the whole stored history (more than sample_dates when limited_by is not empty). */
  history_dates: number | null;
  limited_by: StrategyLimit[];
  dates_with_picks: number;
  avg_picks: number;
  horizons: StrategyHorizon[];
  curve: StudyCurve | null;
  latest_picks: StrategyPick[];
  notes: string[];
  /** Missing or empty for runs stored before these existed. */
  phases?: MarketPhase[];
  market_weighting?: "cap" | "equal" | null;
  market_timing?: MarketTiming | null;
  /** Version of the market rule used; null or missing with a market filter: the old rule. */
  market_rule_version?: number | null;
  /** Every starting week on its own; `curve` and `phases` are their average. */
  offsets?: OffsetResult[];
  /** The defensive list on the newest sample date (empty without a defensive rule). */
  latest_defensive_picks?: StrategyPick[];
};

export type VerdictCheck = { code: string; ok: boolean; text: string };

export type StrategyVerdict = {
  level: VerdictLevel;
  headline: string;
  checks: VerdictCheck[];
  caveats: string[];
};

export type StrategyRun = {
  id: string;
  user_id: string;
  created_at: string;
  status: StrategyStatus;
  source: StrategySource;
  goal: string;
  model: string | null;
  attempts: number;
  proposal: Record<string, unknown> | null;
  errors: string[];
  spec: StrategySpec | null;
  result: StrategyResult | null;
  verdict: StrategyVerdict | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  tried_before: number;
};

export type StrategyRunSummary = {
  id: string;
  created_at: string;
  status: StrategyStatus;
  source: StrategySource;
  goal: string;
  name: string | null;
  level: VerdictLevel | null;
  headline: string | null;
  excess_return_pct: number | null;
  total_return_pct: number | null;
};

export type StrategyRunList = { items: StrategyRunSummary[]; total: number };

export type LabMetric = {
  key: string;
  label: string;
  group: string;
  unit: string;
  kind: "number" | "bool" | "score";
  description: string;
  /** First sample date the metric has data on; null when it has none or it is not recorded. */
  history_from: string | null;
  /** Sample dates the metric has data on; 0 = no usable history yet; null = not recorded. */
  history_dates: number | null;
};

export type LabPanel = {
  available: boolean;
  version: string;
  as_of: string | null;
  first_day: string | null;
  sample_dates: number;
};

export type LabMeta = {
  llm_enabled: boolean;
  panel: LabPanel;
  metrics: LabMetric[];
  hold_choices: number[];
  /** Per holding length (as text, e.g. "20"), the fewest sample dates a strategy's metrics must cover. */
  min_history_dates: Record<string, number>;
  top_min: number;
  top_max: number;
  max_filters: number;
  max_goal: number;
  notes: string[];
};
