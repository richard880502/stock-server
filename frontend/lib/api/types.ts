// Response and request shapes returned by the Quant Signal REST API.

export type Regime = "risk_on" | "neutral" | "risk_off";
export type SignalAction = "increase" | "hold" | "reduce" | "avoid";

export type Alert = {
  code: string;
  severity: "info" | "medium" | "high";
  title: string;
  evidence: Record<string, number | string>;
};

export type Signal = {
  symbol: string;
  as_of: string;
  strategy_version: string;
  score: number;
  action: SignalAction;
  regime: Regime;
  confidence: number;
  factors: {
    trend: number;
    momentum: number;
    volume: number;
    relative_strength: number;
    risk_quality: number;
  };
  alerts: Alert[];
  data_available_at: string;
  observations: number;
};

export type MarketEnvironment = {
  market: string;
  as_of: string;
  strategy_version: string;
  score: number;
  regime: Regime;
  confidence: number;
  factors: {
    participation: number;
    advance_decline: number;
    breadth_momentum: number;
    volume_breadth: number;
    institutional_flow: number;
    leverage_quality: number;
  };
  alerts: Alert[];
  latest: {
    total_issues: number;
    advancing_issues: number;
    declining_issues: number;
    above_ma20_issues: number;
    foreign_net_flow: number;
    investment_trust_net_flow: number;
    dealer_net_flow: number;
    futures_net_open_interest: number;
    margin_balance: number;
    turnover_value: number;
    source: string;
  };
  data_available_at: string;
  observations: number;
};

export type BranchTrader = {
  branch_code: string;
  branch_name: string;
  net_shares: number;
  estimated_cost: number | null;
  win_rate: number | null;
};

export type ChipFlow = {
  symbol: string;
  as_of: string;
  score: number;
  confidence: number;
  institutional_observations: number;
  branch_observations: number;
  branch_data_available: boolean;
  branch_data_status: string;
  metrics: {
    foreign_net_5d: number;
    investment_trust_net_5d: number;
    dealer_net_5d: number;
    total_net_20d: number;
    flow_volume_ratio_5d: number;
    foreign_streak: number;
    investment_trust_streak: number;
    foreign_holding_ratio: number | null;
    foreign_holding_change_5d: number | null;
    branch_buy_concentration_5d: number | null;
    branch_sell_concentration_5d: number | null;
    branch_estimated_cost: number | null;
    branch_day_trade_ratio: number | null;
  };
  top_buyers: BranchTrader[];
  top_sellers: BranchTrader[];
  alerts: Alert[];
};

export type LlmStatus = {
  enabled: boolean;
  configured: boolean;
  missing: string[];
  /** "anthropic" (Claude) or "openai_compatible"; absent on older servers. */
  provider?: "anthropic" | "openai_compatible";
  model: string | null;
  base_url: string;
};

export type DataStatus = {
  real_data_ready: boolean;
  bar_series: {
    key: string;
    source: string;
    first_date: string;
    latest_date: string;
    observations: number;
    adjusted_observations: number;
    is_real: boolean;
  }[];
  market_series: {
    key: string;
    source: string;
    first_date: string;
    latest_date: string;
    observations: number;
    is_real: boolean;
  }[];
};

export type Judgement = {
  headline: string;
  stance: "bullish" | "neutral" | "cautious" | "bearish";
  operation_guide: string;
  key_evidence: string[];
  risk_warnings: string[];
  scenarios: { name: string; condition: string; response: string }[];
  limitations: string[];
  evidence_refs?: string[];
};

export type DebateCase = {
  stance: "bullish" | "bearish";
  thesis: string;
  key_evidence: string[];
  counterpoints_to_address: string[];
  evidence_refs?: string[];
};

export type DebateReport = {
  symbol?: string;
  model: string;
  judge_model: string;
  prompt_version: string;
  bull_case: DebateCase;
  bear_case: DebateCase;
  judgement: Judgement;
  as_of?: string;
  data_sufficient?: boolean;
  evidence?: { id: string; source: string; as_of: string; details: Record<string, unknown> }[];
  risk_review?: { summary: string; risk_warnings: string[]; invalidation_conditions: string[]; evidence_refs: string[] } | null;
};

/** Payload of the `meta` / `delta` / `error` events on the LLM SSE stream. */
export type LlmStreamPayload = {
  text?: string;
  model?: string;
  message?: string;
  status?: number;
};

export type EquityPoint = { trading_date: string; equity: number; position: number };

export type BacktestJob = {
  id: string;
  status: "queued" | "running" | "completed" | "failed";
  error: string | null;
  spec?: { symbol: string; start: string; end: string; entry_score: number; exit_score: number };
  result: null | {
    observations: number;
    trades: number;
    total_return: number;
    annualized_return: number;
    annualized_volatility: number;
    sharpe: number | null;
    max_drawdown: number;
    equity_curve: EquityPoint[];
    buy_hold_curve?: EquityPoint[];
    buy_hold_return?: number | null;
    excess_return?: number | null;
    warnings?: string[];
    cost_model?: "tw" | "custom";
    /** True when the last bar is today's intraday provisional bar. */
    provisional_bar?: boolean;
    as_of_time?: string | null;
    transactions?: {
      trading_date: string;
      side: string;
      price: number;
      cost: number;
      equity: number;
    }[];
  };
};

export type ForecastPoint = {
  trading_date: string;
  median: number;
  lower: number;
  upper: number;
};

export type ForecastReport = {
  symbol: string;
  model: string;
  data_through: string;
  last_close: number;
  expected_return: number;
  lookback: number;
  horizon: number;
  history: { trading_date: string; close: number }[];
  points: ForecastPoint[];
  evaluation: {
    windows: number;
    mae_pct: number | null;
    naive_mae_pct: number | null;
    direction_accuracy: number | null;
    interval_coverage: number | null;
  };
  warnings: string[];
};

export type ForecastStatus = { kronos: boolean };

/**
 * One row of GET /api/v1/instruments/search. `tracked: true` = full history is
 * stored (full analysis opens at once); `false` = snapshot only (quick view first).
 */
export type Instrument = {
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  tracked?: boolean | null;
  /** "etf" for exchange-traded funds; absent (older API) or "stock" otherwise. */
  kind?: "stock" | "etf";
};

/** Readiness of signal / backtest / forecast for one stock. */
export type FullAnalysisState = "ready" | "preparing" | "insufficient";

/** One trading session of GET /api/v1/stocks/{symbol}/overview. Flows are in lots (張). */
export type StockDayPoint = {
  trading_date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume_lots: number;
  turnover_value: number;
  change_pct: number | null;
  /** null = that day's exchange report is not out yet (never 0). */
  foreign_net_lots: number | null;
  trust_net_lots: number | null;
  dealer_net_lots: number | null;
  total_net_lots: number | null;
  margin_balance: number | null;
  margin_change: number | null;
  short_balance: number | null;
  short_change: number | null;
};

export type StockSummary = {
  last_close: number;
  day_change_pct: number | null;
  return_5d_pct: number | null;
  return_20d_pct: number | null;
  /** Latest session with published institutional flows; can lag `data_through`. */
  flows_through: string | null;
  foreign_net_5d_lots: number | null;
  total_net_5d_lots: number | null;
  avg_volume_20d_lots: number | null;
};

/** Snapshot-based quick view that works for any listed stock. */
/** One daily candle from `GET /api/v1/bars/{symbol}`. */
export type PriceBar = {
  trading_date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

export type PriceSeries = {
  symbol: string;
  /** "back": latest bar is the real price, history rescaled across ex-dates. */
  adjust: "back" | "none";
  as_of: string | null;
  bars: PriceBar[];
  /** Unadjusted snapshot candles shown while the adjusted history is still being built. */
  provisional?: boolean;
};

export type StockOverview = {
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  data_through: string;
  trading_days: number;
  full_analysis: FullAnalysisState;
  summary: StockSummary;
  /** Ascending by date, up to ~360 sessions. */
  days: StockDayPoint[];
  /** "etf": no flows, credit balances or full analysis exist for this symbol. */
  kind?: "stock" | "etf";
};

export type WatchlistItem = {
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  added_at: string;
  data_through: string | null;
  close: number | null;
  day_change_pct: number | null;
  flows_through: string | null;
  /** Latest published session. */
  foreign_net_1d_lots: number | null;
  /** Last 5 published sessions. */
  total_net_5d_lots: number | null;
  /** Latest closes, oldest first (raw prices), for the sparkline. */
  recent_closes?: number[];
  change_20d_pct?: number | null;
  full_analysis: Exclude<FullAnalysisState, "insufficient">;
  /** Today's latest price when newer than the official close (percent change). */
  latest_price?: number | null;
  latest_change_pct?: number | null;
  latest_at?: string | null;
  latest_source?: "tick" | "snapshot" | null;
};

export type Watchlist = { limit: number; count: number; items: WatchlistItem[] };

export type LoginResponse = { api_key: string };

/** Body of the HTTP 503 the analysis endpoints return while history is being fetched. */
export type SyncPendingBody = {
  detail: string;
  sync_pending: true;
  symbol: string;
};

/** Body shared by the LLM / debate / backtest request payloads. */
export type AnalysisRequest = {
  symbol: string;
  as_of: string;
  market: "TW" | "TWO";
  benchmark: string | null;
  strategy_version: string;
  backtest_job_id: string | null;
};

export type BacktestRequest = {
  symbol: string;
  benchmark: string | null;
  market: "TW" | "TWO" | null;
  strategy_version: string;
  start: string;
  end: string;
  entry_score: number;
  exit_score: number;
  /** null (with sell_tax_bps null) = Taiwan cost model: commission w/ NT$20 min + sell tax. */
  fee_bps: number | null;
  slippage_bps: number;
  sell_tax_bps: number | null;
  include_live_today?: boolean;
  initial_capital: number;
  use_chip_filter: boolean;
  chip_entry_score: number;
  chip_exit_score: number;
};

export type ForecastRequest = {
  symbol: string;
  as_of: string;
  horizon: number;
  lookback: number;
  model: string;
};

export type SyncSymbolRequest = { symbol: string; start: string; end: string };

// ---- Market rankings and capital flows (GET /api/v1/market/*) ----------------

export type MarketMetric =
  | "foreign_net"
  | "trust_net"
  | "dealer_net"
  | "total_net"
  | "volume"
  | "turnover"
  | "change_pct"
  | "margin_change"
  | "short_change";

/** ALL = 上市 + 上櫃, TW = 上市, TWO = 上櫃. */
export type MarketScope = "ALL" | "TW" | "TWO";

export type RankingEntry = {
  rank: number;
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  close: number;
  /** Percent, e.g. 2.5 means +2.5%. */
  day_change_pct: number;
  /** The metric over the window (flows and credit summed, price change compounded). */
  value: number;
  volume_lots: number;
  turnover_value: number;
};

export type MarketRankings = {
  metric: MarketMetric;
  market: MarketScope;
  window: number;
  order: "desc" | "asc";
  as_of: string | null;
  /** Newest session that has data for this metric. */
  data_through: string | null;
  window_start: string | null;
  trading_days: number;
  /** 張 for share-based metrics and credit changes, 元 for turnover, % for change_pct. */
  unit: "張" | "元" | "%";
  /** A newer session whose quotes are out but whose report is not published yet. */
  awaiting_report_date: string | null;
  backfill_pending: boolean;
  entries: RankingEntry[];
};

export type MarketFlowDay = {
  trading_date: string;
  /**
   * NT$ estimates (net shares x that day's close). A day that is not reported
   * yet arrives as 0, so always check institutional_reported / credit_reported.
   */
  foreign_net_value: number;
  trust_net_value: number;
  dealer_net_value: number;
  foreign_net_shares: number;
  trust_net_shares: number;
  dealer_net_shares: number;
  turnover_value: number;
  /** 張. */
  margin_balance: number;
  short_balance: number;
  advancing: number;
  declining: number;
  unchanged: number;
  institutional_reported: boolean;
  credit_reported: boolean;
};

export type MarketFlows = {
  market: MarketScope;
  as_of: string | null;
  data_through: string | null;
  /** Server-side description of how the NT$ values are estimated. */
  value_basis: string;
  backfill_pending: boolean;
  days: MarketFlowDay[];
};

export type MarketDataStatus = {
  market: "TW" | "TWO";
  first_date: string | null;
  last_date: string | null;
  trading_days: number;
  stocks_on_last_day: number;
  /** 0..1 share of sessions with institutional / credit reports. */
  institutional_coverage: number;
  credit_coverage: number;
};

/** "running" a worker is fetching; "queued" a job waits; "idle" history is incomplete with nothing scheduled; "complete" steady state. */
export type BackfillState = "running" | "queued" | "complete" | "idle";

/** One exchange's whole-market backfill, from GET /api/v1/market/backfill-status. */
export type BackfillStatus = {
  market: "TW" | "TWO";
  state: BackfillState;
  lookback_days: number;
  days_total: number;
  days_done: number;
  /** 0-100, one decimal. */
  percent: number;
  /** Null unless a job is running and progressed in the last ten minutes. */
  rate_per_minute: number | null;
  /** Rough estimate in seconds; same null rule as rate_per_minute. */
  eta_seconds: number | null;
  stored_sessions: number;
  sessions_needed_for_score: number;
  latest_score_date: string | null;
  /** The latest stored day already has a score. */
  score_ready: boolean;
};

// ---- 族群輪動 ------------------------------------------------------------

export type SectorQuadrant = "leading" | "weakening" | "lagging" | "improving";

export type SectorReturn = { equal_pct: number | null; weighted_pct: number | null };

export type SectorRrgPoint = { rs_ratio: number; rs_momentum: number };

export type SectorRrg = SectorRrgPoint & { quadrant: SectorQuadrant; trail: SectorRrgPoint[] };

export type SectorRow = {
  code: string;
  name: string;
  stock_count: number;
  /** Keyed by session count: "1", "5", "20". */
  returns: Record<string, SectorReturn>;
  turnover_value: number;
  /** Share (0-1) of the whole market's turnover over the selected window. */
  turnover_share: number;
  turnover_share_avg20: number | null;
  /** turnover_share minus its 20-session average, as a 0-1 difference. */
  turnover_share_change: number | null;
  up_count: number;
  down_count: number;
  flat_count: number;
  breadth_up_pct: number | null;
  institutional_net_lots: number | null;
  institutional_net_value: number | null;
  rrg: SectorRrg | null;
};

export type SectorRotation = {
  window: number;
  as_of: string | null;
  mode: "close" | "intraday";
  /** "unavailable": inside the session but no intraday snapshots are stored yet. */
  intraday_status: "live" | "unavailable" | "not_applicable";
  data_through: string | null;
  /** ISO timestamp: the intraday snapshot time, or when the closing data became available. */
  data_time: string | null;
  trading_days: number;
  institutional_through: string | null;
  unclassified_count: number;
  classification_ready: boolean;
  market_turnover_value: number;
  market_return_equal_pct: Record<string, number | null>;
  backfill_pending: boolean;
  sectors: SectorRow[];
};

export type SectorStockSort = "window_return" | "day_change" | "turnover" | "institutional";

export type SectorStockEntry = {
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  close: number;
  day_change_pct: number | null;
  window_return_pct: number | null;
  volume_lots: number;
  turnover_value: number;
  institutional_net_lots: number | null;
};

export type SectorStocks = {
  code: string;
  name: string;
  window: number;
  mode: "close" | "intraday";
  data_through: string | null;
  data_time: string | null;
  backfill_pending: boolean;
  entries: SectorStockEntry[];
};

/* ---- Whole-market screener (選股), contract v1: see SCREENER_SPEC.md §4 ---- */

export type ScreenerOrder = "desc" | "asc";

export type ScreenerFactorInput = {
  key: string;
  weight: number;
  /** Optional: the input is used negated (lower raw value scores higher). */
  invert?: boolean;
  /** Uses |value| (with invert: a smaller magnitude scores higher). */
  absolute?: boolean;
};

/** A 0–100 cross-sectional score (momentum, flow, …). */
export type ScreenerFactor = {
  key: string;
  label: string;
  /** Compact label for column headers and phone cards; fall back to `label` when absent. */
  short?: string;
  kind: "score";
  group: string;
  unit: string;
  description: string;
  higher_is_better: boolean;
  inputs: ScreenerFactorInput[];
};

export type ScreenerMetric = {
  key: string;
  label: string;
  /** Compact label for column headers and phone cards; fall back to `label` when absent. */
  short?: string;
  group: string;
  /** "%", "張", "元", "日", … ; booleans may use kind "bool" or unit "bool". */
  unit: string;
  decimals?: number | null;
  description: string;
  higher_is_better: boolean | null;
  /** Optional hints; the client falls back to heuristics when the server omits them. */
  kind?: "number" | "bool" | "text";
  signed?: boolean;
};

export type ScreenerGroup = { key: string; label: string };

export type ScreenerPresetFilter = {
  key: string;
  min?: number | null;
  max?: number | null;
  /** Boolean metric that must be true (any of these spellings is accepted). */
  flag?: boolean;
  value?: boolean;
  equals?: boolean;
};

export type ScreenerPreset = {
  key: string;
  label: string;
  /** Which zone of the preset picker it sits in (absent from older servers). */
  tier?: "recommended" | "other" | "data";
  description: string;
  sort: string;
  order: ScreenerOrder;
  filters: ScreenerPresetFilter[];
  columns: string[];
  /** Metric keys the filters / sort depend on (absent from older servers). */
  requires?: string[];
};

export type ScreenerIndustry = { code: string; name: string; count: number };

export type ScreenerMeta = {
  version: string;
  factors: ScreenerFactor[];
  metrics: ScreenerMetric[];
  groups: ScreenerGroup[];
  presets: ScreenerPreset[];
  industries: ScreenerIndustry[];
};

export type ScreenerEntry = {
  rank: number;
  symbol: string;
  name: string;
  market: "TW" | "TWO";
  industry_code: string | null;
  industry_name: string | null;
  close: number;
  change_pct: number | null;
  avg_turnover_20d: number | null;
  composite: number | null;
  scores: Record<string, number | null>;
  metrics: Record<string, number | boolean | string | null>;
  highlights: string[];
  /** "disposition" (處置) / "attention" (注意). */
  flags: string[];
};

export type ScreenerResponse = {
  version: string;
  market: MarketScope;
  as_of: string | null;
  data_through: string | null;
  flow_through: string | null;
  preset: string | null;
  sort: string;
  order: ScreenerOrder;
  universe: number;
  matched: number;
  limit: number;
  offset: number;
  snapshot_pending: boolean;
  /** Server explanation shown above the results (e.g. the date is outside the retained range). */
  notice?: string | null;
  /** Metric keys no stock of the snapshot has a value for yet (history still filling). */
  unavailable_metrics?: string[];
  entries: ScreenerEntry[];
};

/* ---- Screener factor study (因子成效): GET /api/v1/market/screener/study ---- */

export type StudyParams = {
  step: number;
  lag: number;
  horizons: number[];
  buckets: number;
  min_turnover: number;
  top_n: number;
  cost_pct: number;
  early_share: number;
  first_day: string;
  last_day: string;
  split_day: string;
  sample_dates: number;
};

/** One metric or score at one horizon. Percent fields are in percent units; shares are 0..1. */
export type StudyMetricRecord = {
  kind: "metric" | "score";
  key: string;
  horizon: number;
  dates: number;
  names: number;
  first_day: string;
  last_day: string;
  ic_mean: number;
  ic_ir: number | null;
  ic_t: number | null;
  ic_positive_share: number;
  ic_early: number | null;
  ic_late: number | null;
  bucket_excess_pct: number[];
  spread_pct: number;
  top_excess_early_pct: number | null;
  top_excess_late_pct: number | null;
};

/** One preset's top-N list at one horizon. */
export type StudySelectionRecord = {
  key: string;
  horizon: number;
  dates: number;
  avg_count: number;
  first_day: string;
  last_day: string;
  excess_pct: number;
  median_excess_pct: number;
  win_share: number;
  hit_share: number;
  excess_early_pct: number | null;
  excess_late_pct: number | null;
  worst_excess_pct: number;
  raw_return_pct: number;
  independent_dates: number;
  independent_net_excess_pct: number | null;
  independent_win_share: number | null;
  /** Sample dates on which the average liquid stock rose / did not rise. */
  up_market_dates?: number;
  excess_up_market_pct?: number | null;
  down_market_dates?: number;
  excess_down_market_pct?: number | null;
  /** The list's own mean return on down-market dates, percent. */
  raw_down_market_pct?: number | null;
  /** Set when the preset's rules were chosen after looking at the history up to this day. */
  designed_on?: string | null;
  /** Sample dates after `designed_on` (the only fair test), and the mean excess on them. */
  after_design_dates?: number;
  excess_after_design_pct?: number | null;
  /** Mean over the sample dates of the picks' median return over the 20 / 60 sessions before
   *  they were picked, percent: how far the list had already risen when it was chosen. */
  entry_ret_20d_pct?: number | null;
  entry_ret_60d_pct?: number | null;
};

/** A preset's top-N list held and rebalanced over the sample period; both series start at 1. */
export type StudyCurvePoint = { day: string; equity: number; benchmark: number };

export type StudyCurve = {
  key: string;
  hold_sessions: number;
  top_n: number;
  rebalances: number;
  points: StudyCurvePoint[];
  total_return_pct: number;
  benchmark_return_pct: number;
  excess_return_pct: number;
  max_drawdown_pct: number;
  /** Excess return when the first purchase is made one, two, ... sample dates later. */
  start_excess_pct?: number[];
  benchmark_max_drawdown_pct: number;
  avg_turnover: number;
  cost_paid_pct: number;
  periods: number;
  period_win_share: number | null;
};

/** A preset's list cut at a larger size than the main record's (top 50, top 100). */
export type StudySizeRecord = {
  key: string;
  top_n: number;
  horizon: number;
  dates: number;
  /** Stocks really listed on average; below `top_n` when the preset has fewer matches. */
  avg_count: number;
  excess_pct: number;
  win_share: number;
  excess_early_pct: number | null;
  excess_late_pct: number | null;
};

export type ScreenerStudyReport = {
  id: string;
  version: string;
  as_of: string;
  computed_at: string;
  params: StudyParams;
  universe_names: number;
  universe_return_pct: Record<string, number>;
  metrics: StudyMetricRecord[];
  presets: StudySelectionRecord[];
  curves?: StudyCurve[];
  /** The same figure for every liquid stock, keyed by "20" and "60". */
  universe_entry_ret_pct?: Record<string, number> | null;
  /** The same preset lists cut at 50 and 100 stocks instead of `params.top_n`. */
  preset_sizes?: StudySizeRecord[];
};

export type ScreenerStudyResponse = { report: ScreenerStudyReport | null; notes: string[] };

/**
 * 大盤進退場. Mirrors src/quant_signal/domain/market_timing.py; percentages are percent
 * (5.0 = 5%).
 */
export type TimingPerformance = {
  /** Null under one year of history. */
  annualized_pct: number | null;
  max_drawdown_pct: number;
  in_market_pct: number;
};

export type TimingRoundTrip = {
  exit_date: string;
  exit_close: number;
  entry_date: string | null;
  entry_close: number | null;
  /** Buy-back against sale price: negative means cheaper. */
  diff_pct: number | null;
  open_diff_pct: number | null;
};

export type MarketTiming = {
  market: "TW" | "TWO";
  window: number;
  confirm: number;
  cost_pct: number;
  as_of: string | null;
  latest_close: number | null;
  history_start: string | null;
  history_sessions: number;
  averages: { window: number; value: number | null; distance_pct: number | null }[];
  state: "holding" | "cash" | null;
  last_switch: {
    action: "exit" | "enter";
    signal_date: string;
    /** The three execution fields are null until the next session's close. */
    execution_date: string | null;
    execution_close: number | null;
    change_since_pct: number | null;
  } | null;
  streak_days: number | null;
  days_needed: number | null;
  threshold: { value: number; distance_pct: number; move_needed_pct: number } | null;
  high: { close: number; date: string; distance_pct: number } | null;
  low: { close: number; date: string } | null;
  trips: TimingRoundTrip[];
  summary: {
    exits: number;
    cheaper: number;
    average_saved_pct: number | null;
    dearer: number;
    average_extra_pct: number | null;
    open: boolean;
  } | null;
  comparison: {
    start_date: string;
    end_date: string;
    rule: TimingPerformance;
    buy_and_hold: TimingPerformance;
  } | null;
};

export type OptionsTiltPerformance = {
  annualized_pct: number;
  max_drawdown_pct: number;
  in_market_pct: number;
};

/** GET /api/v1/market/options-tilt: foreign investors' TXO call-minus-put net value. */
export type OptionsTilt = {
  /** Latest day with option data (YYYY-MM-DD). */
  as_of: string | null;
  window: number;
  cost_pct: number;
  /** Enough history for a reading. */
  ready: boolean;
  sessions: number;
  /** 0 when ready. */
  sessions_needed: number;
  history_start: string | null;
  latest: {
    net_value_ntd_k: number;
    call_net_value_ntd_k: number;
    put_net_value_ntd_k: number;
    z: number | null;
  } | null;
  state: "bullish" | "bearish" | null;
  /** First day of the current state. */
  since: string | null;
  sessions_in_state: number | null;
  switches_past_year: number | null;
  index_close: number | null;
  comparison: {
    start: string;
    end: string;
    rule: OptionsTiltPerformance;
    buy_and_hold: OptionsTiltPerformance;
  } | null;
  tracking: {
    start: string;
    sessions: number;
    rule_return_pct: number;
    buy_and_hold_return_pct: number;
    in_market_pct: number;
  } | null;
  series: { date: string; z: number; index_close: number | null }[];
};
