// Pure decisions for the strategy lab section: what to show, when to poll, which message to use.
// No React, no DOM, no fetching, so each rule can be tested on its own.
import { ApiError } from "@/lib/api/errors";
import type { LabMeta, LabMetric, StrategyStatus } from "@/lib/api/strategy-lab-types";
import type { ScreenerPreset } from "@/lib/api/types";
import { isPending } from "./describe";

export const POLL_INTERVAL_MS = 3000;
/** A run still queued or running after this long is left alone; it can be reopened from the history. */
export const POLL_LIMIT_MS = 5 * 60 * 1000;
export const HISTORY_PAGE = 20;

export const EXAMPLE_GOALS: readonly string[] = [
  "法人連續買超、營收持續成長的中小型股",
  "低本益比、高殖利率、波動小的股票",
  "近期股價轉強、成交量放大的股票",
];

// ---- View switch (?view=lab) ----------------------------------------------------------------

export type BacktestViewKind = "single" | "lab";

export const VIEW_LABEL: Record<BacktestViewKind, string> = {
  single: "單一個股回測",
  lab: "選股策略實驗室",
};

/** `?view=lab` opens the lab; anything else (absent, unknown) is the single-stock page. */
export function parseView(value: string | null | undefined): BacktestViewKind {
  return value === "lab" ? "lab" : "single";
}

/** Link target for a view; other query parameters (e.g. `symbol`) are kept, `view` is set or dropped. */
export function viewHref(view: BacktestViewKind, current: URLSearchParams | null): string {
  const params = new URLSearchParams(current ?? undefined);
  if (view === "lab") params.set("view", "lab");
  else params.delete("view");
  const query = params.toString();
  return query ? `/backtest?${query}` : "/backtest";
}

/** `?run=<id>` keeps the opened run, so going back from a stock page shows it again. */
export const RUN_PARAM = "run";

export function runHref(current: URLSearchParams, id: string): string {
  const params = new URLSearchParams(current);
  params.set(RUN_PARAM, id);
  return viewHref("lab", params);
}

// ---- Ready-made combinations (the screener's presets, no model call) --------------------------

/** Offered first, in this order; the other presets follow in the server's order. */
export const FEATURED_PRESETS: readonly string[] = ["revenue_surprise", "chip_momentum"];
export const QUICK_TOP_CHOICES: readonly number[] = [10, 20, 30];
/** The lab's own market filter: every one of the last `confirm` closes above the average. */
export const QUICK_MARKET_FILTER = { kind: "index_above_ma", window: 60, confirm: 3 } as const;

export type QuickChoice = { presetKey: string; holdSessions: number; topN: number; marketRule: boolean };

export const QUICK_DEFAULT: QuickChoice = {
  presetKey: FEATURED_PRESETS[0],
  holdSessions: 20,
  topN: 20,
  marketRule: false,
};

export function orderPresets(presets: readonly ScreenerPreset[]): ScreenerPreset[] {
  const rank = (preset: ScreenerPreset) => {
    const index = FEATURED_PRESETS.indexOf(preset.key);
    return index === -1 ? FEATURED_PRESETS.length : index;
  };
  return [...presets].sort((a, b) => rank(a) - rank(b));
}

/** The chosen preset, or the first offered one when the choice is not among them. */
export function chosenPreset(presets: readonly ScreenerPreset[], key: string): ScreenerPreset | null {
  return presets.find((preset) => preset.key === key) ?? presets[0] ?? null;
}

/** The body of POST /strategy-lab/runs that tests a screener preset as it is. */
export function presetSpec(preset: ScreenerPreset, choice: QuickChoice): Record<string, unknown> {
  const filters = preset.filters.map((filter) => {
    const flag = filter.equals ?? filter.value ?? filter.flag;
    if (typeof flag === "boolean") return { key: filter.key, equals: flag };
    return {
      key: filter.key,
      ...(typeof filter.min === "number" ? { min: filter.min } : {}),
      ...(typeof filter.max === "number" ? { max: filter.max } : {}),
    };
  });
  const tail = choice.marketRule ? "・大盤濾網" : "";
  return {
    name: `${preset.label}・${choice.holdSessions}日・${choice.topN}檔${tail}`,
    filters,
    sort: preset.sort,
    order: preset.order,
    top_n: choice.topN,
    hold_sessions: choice.holdSessions,
    ...(choice.marketRule ? { market_filter: { ...QUICK_MARKET_FILTER } } : {}),
  };
}

/** A preset needs the stored history, not the AI model. */
export function canRunPreset(gate: LabGate): boolean {
  return gate === "ready" || gate === "llm";
}

// ---- What the form may do ---------------------------------------------------------------------

/**
 * `guest`: an API-key or password session (the lab is for signed-in users only).
 * `loading`: meta not answered yet. `panel`: stored history not ready. `llm`: AI not configured.
 */
export type LabGate = "guest" | "loading" | "panel" | "llm" | "ready";

export function labGate(signedIn: boolean | null, meta: LabMeta | null): LabGate {
  if (signedIn === false) return "guest";
  if (!meta) return "loading";
  if (!meta.panel.available) return "panel";
  if (!meta.llm_enabled) return "llm";
  return "ready";
}

export function canSubmit(gate: LabGate, goal: string, maxGoal: number, submitting: boolean): boolean {
  if (gate !== "ready" || submitting) return false;
  const text = goal.trim();
  return text.length > 0 && goal.length <= maxGoal;
}

/** "12/200" */
export function goalCounter(goal: string, maxGoal: number): string {
  return `${goal.length}/${maxGoal}`;
}

/** Stored-history line from meta. */
export function historyLine(meta: LabMeta): string | null {
  if (!meta.panel.available || !meta.panel.as_of) return null;
  return `歷史到 ${meta.panel.as_of}，共 ${meta.panel.sample_dates} 個取樣日`;
}

export type HistoryGroups = {
  /** Metrics that cannot be tested at all yet: fewer sample dates than the shortest holding needs. */
  unusable: LabMetric[];
  /** Metrics that can be tested, but on fewer sample dates than the whole history. */
  short: LabMetric[];
};

/** Which metrics have less history than the stored history itself; null when it is not recorded. */
export function historyGroups(meta: LabMeta): HistoryGroups | null {
  if (!meta.panel.available) return null;
  const recorded = meta.metrics.filter((metric) => metric.history_dates !== null);
  if (recorded.length === 0) return null;
  const values = Object.values(meta.min_history_dates);
  const least = values.length > 0 ? Math.min(...values) : 1;
  const unusable: LabMetric[] = [];
  const short: LabMetric[] = [];
  for (const metric of recorded) {
    const dates = metric.history_dates ?? 0;
    if (dates < least) unusable.push(metric);
    else if (dates < meta.panel.sample_dates) short.push(metric);
  }
  // Array#sort is stable, so metrics with the same count keep the catalogue order.
  short.sort((a, b) => (a.history_dates ?? 0) - (b.history_dates ?? 0));
  return { unusable, short };
}

/** "本益比（51 個取樣日，2025-11-21 起）" for a metric with a shorter history. */
export function historyLabel(metric: LabMetric): string {
  if (metric.history_from !== null) {
    return `${metric.label}（${metric.history_dates} 個取樣日，${metric.history_from} 起）`;
  }
  return `${metric.label}（${metric.history_dates ?? 0} 個取樣日）`;
}

// ---- Waiting ------------------------------------------------------------------------------------

export const WAIT_ESTIMATE = "約 1–3 分鐘";

/** "已等 45 秒" / "已等 2 分 5 秒" */
export function elapsedText(elapsedMs: number): string {
  const seconds = Math.max(0, Math.floor(elapsedMs / 1000)) || 0;
  const minutes = Math.floor(seconds / 60);
  return minutes > 0 ? `已等 ${minutes} 分 ${seconds % 60} 秒` : `已等 ${seconds} 秒`;
}

// ---- Polling ------------------------------------------------------------------------------------

export type PollDecision = "poll" | "timeout" | "stop";

/** Keep polling a queued/running run until it ends; give up after POLL_LIMIT_MS of waiting. */
export function pollDecision(status: StrategyStatus, elapsedMs: number): PollDecision {
  if (!isPending(status)) return "stop";
  return elapsedMs >= POLL_LIMIT_MS ? "timeout" : "poll";
}

/** A failed poll is retried unless the server answered with a 4xx (gone, not allowed, ...). */
export function shouldRetryPoll(error: unknown): boolean {
  return !(error instanceof ApiError && error.status >= 400 && error.status < 500);
}

/** The history list is reloaded when a run that was pending has ended. */
export function finishedWhilePolling(before: StrategyStatus, after: StrategyStatus): boolean {
  return isPending(before) && !isPending(after);
}

// ---- Error messages ---------------------------------------------------------------------------

const STATUS_FALLBACK: Record<number, string> = {
  403: "策略實驗室需要以 Google 帳戶登入；使用 API 金鑰或密碼登入時無法使用。",
  409: "歷史資料還在準備中，暫時無法測試，請稍後再試。",
  422: "需求內容無法處理，請換個說法再試一次。",
  429: "今日的 AI 使用次數或測試次數已達上限，請稍後再試。",
  503: "AI 模型目前無法使用，請稍後再試。",
};

/**
 * The text of the red alert line. The server's own `detail` is shown as it is; when the API
 * client had to make up its generic "服務回應異常" text, a plain per-status message is used instead.
 */
export function labErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const generic = /^服務回應異常/.test(error.message);
    if (error.message && !generic) return error.message;
    return STATUS_FALLBACK[error.status] ?? "策略實驗室暫時無法使用，請稍後再試。";
  }
  const message = error instanceof Error ? error.message : "";
  if (/failed to fetch|load failed|networkerror|network request failed/i.test(message)) {
    return "無法連線到量化服務，請確認網路正常後再試一次。";
  }
  return "發生未預期的錯誤，請稍後再試。";
}
