/**
 * 進出場建議 (playbook): /api/v1/playbook/*. The types mirror
 * src/quant_signal/domain/playbook.py field for field (tests/test_playbook_contract.py
 * compares the names). Percentages are percent (5.0 = 5%), dates are ISO strings.
 */
import { apiUrl, fetchJson, postJson } from "./client";
import { ApiError } from "./errors";

type Init = Pick<RequestInit, "signal">;

export type PlaybookStatus = "enter" | "wait" | "avoid" | "not_listed" | "insufficient";
export type HoldingState = "hold" | "watch" | "exit";
export type RulebookStatus = "active" | "shadow" | "retired";
export type OddsState = "ready" | "computing" | "insufficient" | "unavailable";
export type OddsGrade = "enough" | "weak" | "poor";
export type FactGrade = "tested_useful" | "tested_useless" | "risk_only" | "untested";
/** "pass": the sentence in `required_text` holds; for an exit condition, it is triggered. */
export type ConditionStatus = "pass" | "fail" | "unknown";
export type Book = "live" | "blocked" | "shadow";
export type TradeState = "pending" | "open" | "closed" | "unfilled" | "void";
export type MarketCode = "TW" | "TWO";
export type ClaimOp = "gt" | "lt" | "positive" | "negative" | "is_true" | "is_false";
export type DebateView = "agree" | "caution" | "disagree";
export type RulingVerdict = "stands" | "weak" | "rejected";
export type DebateStatus = "running" | "done" | "failed";
export type DebateStage = "arguing" | "checking" | "judging" | "done";

/** The words for the statuses; show them with the text, never by colour alone. */
export const PLAYBOOK_STATUS_LABEL: Record<PlaybookStatus, string> = {
  enter: "可進場",
  wait: "等待",
  avoid: "避開",
  not_listed: "不在名單",
  insufficient: "資料不足",
};

export const HOLDING_STATE_LABEL: Record<HoldingState, string> = {
  hold: "續抱",
  watch: "留意",
  exit: "出場條件已觸發",
};

export type RulebookRef = {
  id: string;
  version: number;
  label: string;
  designed_on: string;
  active_since: string | null;
  stats_checked: boolean;
};

export type OddsSlice = {
  label: string;
  first_day: string;
  last_day: string;
  trades: number;
  expectancy_pct: number;
  /** Win rate, payoff and median are all null together; then none of them is shown. */
  win_rate_pct: number | null;
  payoff: number | null;
  median_pct: number | null;
  excess_pct: number | null;
};

export type Odds = {
  trades: number;
  entry_dates: number;
  unfilled: number;
  open_trades: number;
  /** Left out: a price change beyond the daily limits. */
  void: number;
  win_rate_pct: number;
  avg_win_pct: number;
  avg_loss_pct: number;
  payoff: number;
  breakeven_win_pct: number;
  expectancy_pct: number;
  median_pct: number;
  worst_pct: number;
  win_rate_low: number;
  win_rate_high: number;
  expectancy_low: number;
  expectancy_high: number;
  mae_p90_pct: number;
  median_sessions: number;
  baseline_pct: number | null;
  excess_pct: number | null;
  by_year: OddsSlice[];
  early: OddsSlice | null;
  late: OddsSlice | null;
  after_design_trades: number;
  first_day: string;
  last_day: string;
  designed_on: string;
};

export type OddsSet = {
  setup: string;
  label: string;
  normal: Odds | null;
  market_ignored: Odds | null;
  evidence_grade: OddsGrade | null;
};

export type Fact = {
  id: string;
  label: string;
  value: boolean | number | string;
  unit: string;
  /** Formatted by the backend; show this, not `value`. */
  text: string;
  as_of: string;
  source: string;
  grade: FactGrade;
  in_stats: boolean;
};

export type MissingFact = {
  id: string;
  label: string;
};

export type Condition = {
  key: string;
  label: string;
  status: ConditionStatus;
  actual_text: string;
  required_text: string;
  needed_text: string;
  in_stats: boolean;
  fact_ids: string[];
};

export type Level = {
  key: string;
  label: string;
  price: number;
  change_pct: number;
  note: string;
  in_rules: boolean;
  /** NT$ lost on a NT$100,000 purchase, costs included (only `typical_deep_dip`). */
  loss_per_100k: number | null;
};

export type Contradiction = {
  key: string;
  text: string;
  fact_ids: string[];
};

export type AvoidReason = {
  key: string;
  label: string;
  text: string;
  fact_ids: string[];
};

export type SetupMatch = {
  key: string;
  label: string;
  rank: number;
  rank_now: number | null;
  evidence_grade: OddsGrade | null;
};

export type EntryPlan = {
  conditions: Condition[];
  when_text: string;
  valid_until: string | null;
  sessions_left: number | null;
};

export type ExitPlan = {
  /** Any one of these triggers. */
  conditions: Condition[];
  when_text: string;
  next_review_text: string;
};

export type TriggeredExit = {
  key: string;
  label: string;
  trigger_date: string;
  text: string;
};

export type HoldingVerdict = {
  status: HoldingState;
  headline: string;
  entry_date: string;
  cost_price: number | null;
  /** Against the user's cost only; null without a cost. */
  pnl_pct: number | null;
  return_pct: number | null;
  conditions: Condition[];
  triggered: TriggeredExit[];
  /** False: not bought by the rules, so the win rate is not about this purchase. */
  rule_bought: boolean;
  note: string | null;
};

export type HoldingInput = {
  entry_date: string;
  cost_price?: number | null;
};

export type HoldingItem = {
  symbol: string;
  name: string;
  entry_date: string;
  cost_price: number | null;
  holding: HoldingVerdict | null;
  disclaimer: string;
};

export type HoldingsResponse = {
  items: HoldingItem[];
  disclaimer: string;
};

export type PlaybookVerdict = {
  symbol: string;
  name: string;
  market: MarketCode;
  as_of: string | null;
  review_date: string | null;
  data_complete: boolean;
  data_note: string | null;
  rulebook: RulebookRef;
  setup: SetupMatch | null;
  also_matches: SetupMatch[];
  status: PlaybookStatus;
  headline: string;
  status_reason: string;
  entry: EntryPlan;
  exits: ExitPlan;
  avoid: AvoidReason[];
  levels: Level[];
  contradictions: Contradiction[];
  odds: Odds | null;
  odds_if_market_ignored: Odds | null;
  odds_state: OddsState;
  evidence_grade: OddsGrade | null;
  holding: HoldingVerdict | null;
  facts: Fact[];
  missing: MissingFact[];
  disclaimer: string;
};

export type TodayMarket = {
  /** Share the market rule holds, 0 to 1. */
  exposure: number;
  state_text: string;
  change_text: string;
  summary_text: string;
};

export type TodayEntry = {
  symbol: string;
  name: string;
  market: MarketCode;
  rank: number;
  rank_now: number | null;
  status: PlaybookStatus;
  reason_text: string;
  is_new: boolean;
  /** Lists in a row with the stock in them; `listed_text` says it in words. */
  weeks_on_list: number;
  listed_text: string;
  on_both_lists: boolean;
  close: number | null;
  change_pct: number | null;
};

export type TodayList = {
  setup: string;
  label: string;
  odds: Odds | null;
  odds_state: OddsState;
  evidence_grade: OddsGrade | null;
  entries: TodayEntry[];
  /** Why there is no list; absent in days stored before the field existed. */
  note?: string | null;
};

export type DroppedEntry = {
  setup: string;
  symbol: string;
  name: string;
};

export type RecordLine = {
  closed: number;
  wins: number;
  losses: number;
  open: number;
  text: string;
};

export type PlaybookToday = {
  /** Null before the first computation; `data_note` says so. */
  as_of: string | null;
  review_date: string | null;
  data_complete: boolean;
  data_note: string | null;
  rulebook: RulebookRef | null;
  market: TodayMarket | null;
  lists: TodayList[];
  dropped: DroppedEntry[];
  /** When the lists change. */
  refresh_text: string;
  record_line: RecordLine | null;
  disclaimer: string;
};

export type RulebookSetupView = {
  key: string;
  label: string;
};

export type RulebookView = RulebookRef & {
  status: RulebookStatus;
  setups: RulebookSetupView[];
  plain_text: string[];
  odds_by_setup: Record<string, OddsSet>;
};

export type RulesResponse = {
  active_id: string | null;
  rulebooks: RulebookView[];
  disclaimer: string;
};

export type PlaybookTrade = {
  id: string;
  rulebook_id: string;
  version: number;
  setup: string;
  symbol: string;
  name: string;
  review_date: string;
  book: Book;
  state: TradeState;
  signal_date: string | null;
  entry_date: string | null;
  entry_close: number | null;
  exit_date: string | null;
  exit_close: number | null;
  exit_reason: string | null;
  /** Of an open trade: its return so far. */
  net_return_pct: number | null;
  baseline_pct: number | null;
  index_return_pct: number | null;
  mae_pct: number | null;
  sessions: number;
  note: string | null;
};

export type RecordSummary = {
  rulebook_id: string;
  version: number;
  setup: string;
  setup_label: string;
  book: Book;
  closed: number;
  wins: number;
  losses: number;
  open: number;
  unfilled: number;
  void: number;
  open_avg_pct: number | null;
  /** Null until enough trades have closed: then show the counts only. */
  live_odds: Odds | null;
  historical_odds: Odds | null;
  entry_weeks: number;
  comparison_text: string | null;
  warning_text: string | null;
};

export type RecordResponse = {
  summaries: RecordSummary[];
  trades: PlaybookTrade[];
  total: number;
  disclaimer: string;
};

export type TextPart = {
  text: string;
  /** Set on a number the reader can open; the fact is in `DebateResult.facts`. */
  fact_id: string | null;
};

export type CheckResult = {
  left: string;
  op: ClaimOp;
  right: string | null;
  holds: boolean;
  text: string;
};

export type DebateClaim = {
  id: string;
  parts: TextPart[];
  checks: CheckResult[];
  fact_ids: string[];
  status: "accepted" | "returned";
  verdict: RulingVerdict | null;
  reason: TextPart[];
  /** The most the program lets this claim be ruled, from the evidence it quotes. */
  max_verdict?: RulingVerdict | null;
  /** Why the program lowered the judge's ruling; `reason` stays the judge's own. */
  ceiling_note?: string | null;
};

export type DebateConcession = {
  fact_id: string;
  parts: TextPart[];
};

export type DebateSide = {
  claims: DebateClaim[];
  strongest: string | null;
  concede: DebateConcession | null;
  note: string | null;
};

export type WatchItem = {
  parts: TextPart[];
  fact_ids: string[];
};

/** The rule conclusion the debate was about, stored when it finished. */
export type DebateRule = {
  status: PlaybookStatus;
  headline: string;
  close: number | null;
  market_state: string | null;
};

export type DebateResult = {
  /** Absent on debates stored before the field existed. */
  rule?: DebateRule | null;
  view: DebateView;
  summary: TextPart[];
  bull: DebateSide;
  bear: DebateSide;
  watch_items: WatchItem[];
  facts: Fact[];
};

/** Both sides once the program checked them; the judge has not ruled (`verdict` is null). */
export type DebatePreview = {
  bull: DebateSide;
  bear: DebateSide;
  facts: Fact[];
};

export type PlaybookDebate = {
  id: string;
  symbol: string;
  as_of: string;
  status: DebateStatus;
  stage: DebateStage;
  model: string;
  prompt_version: string;
  started_at: string;
  finished_at: string | null;
  seconds: number | null;
  /** Why it failed; on an outdated debate, why the run after it failed a moment ago. */
  error: string | null;
  result: DebateResult | null;
  /** The debate is about earlier evidence, or an earlier debate format. */
  outdated?: boolean;
  /** What changed since, in the program's words; only when `outdated`. */
  changes?: string[];
  /** Only while running, at the "judging" stage. */
  preview?: DebatePreview | null;
  disclaimer: string;
};

export type RecordQuery = {
  rulebook?: string;
  version?: number;
  setup?: string;
  state?: TradeState;
  book?: Book;
  symbol?: string;
  limit?: number;
  offset?: number;
};

const base = "/api/v1/playbook";

const stock = (symbol: string) => apiUrl(`${base}/stocks/${encodeURIComponent(symbol)}`);
const holdingUrl = (symbol: string) => apiUrl(`${base}/holdings/${encodeURIComponent(symbol)}`);

export const getPlaybookToday = (init?: Init) => fetchJson<PlaybookToday>(apiUrl(`${base}/today`), init);

export const getPlaybookStock = (symbol: string, init?: Init) =>
  fetchJson<PlaybookVerdict>(stock(symbol), init);

export const getPlaybookRules = (init?: Init) => fetchJson<RulesResponse>(apiUrl(`${base}/rules`), init);

export function getPlaybookRecord(query: RecordQuery = {}, init?: Init): Promise<RecordResponse> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const search = params.size ? `?${params}` : "";
  return fetchJson<RecordResponse>(apiUrl(`${base}/record${search}`), init);
}

/** Needs a Google sign-in (as do the two writes below). */
export const listPlaybookHoldings = (init?: Init) =>
  fetchJson<HoldingsResponse>(apiUrl(`${base}/holdings`), init);

export const savePlaybookHolding = (symbol: string, body: HoldingInput, init?: Init) =>
  fetchJson<HoldingItem>(holdingUrl(symbol), {
    ...init,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

/** Sold: answers 204. */
export const deletePlaybookHolding = async (symbol: string, init?: Init): Promise<void> => {
  await fetchJson<unknown>(holdingUrl(symbol), { ...init, method: "DELETE" });
};

/** The newest finished debate (see `outdated`) or the running one; null when there is none. No quota, no model. */
export async function getPlaybookDebate(symbol: string, init?: Init): Promise<PlaybookDebate | null> {
  try {
    return await fetchJson<PlaybookDebate>(`${stock(symbol)}/debate`, init);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

/** Starts a debate (uses one LLM quota) or answers the existing one; poll while "running". */
export const startPlaybookDebate = (symbol: string, init?: Init) =>
  postJson<PlaybookDebate>(`${stock(symbol)}/debate`, {}, init);
