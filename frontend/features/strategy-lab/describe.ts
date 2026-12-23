// Pure helpers for the strategy lab (策略實驗室): turn a validated strategy and a run
// status into plain Traditional Chinese wording. No React, no DOM, no fetching.
import type {
  DefensiveRule,
  MarketFilter,
  MarketTiming,
  OffsetResult,
  StrategyRun,
  StrategyFilter,
  StrategySpec,
  StrategyStatus,
  StrategyUniverse,
  VerdictLevel,
} from "@/lib/api/strategy-lab-types";

const MISSING = "—";

/** Thousands separators, at most 2 decimals, no trailing zeros. */
const numberText = (value: number): string => value.toLocaleString("en-US", { maximumFractionDigits: 2 });

/**
 * 12345678.9 元 -> "1,234.57 萬元"; numbers below 10,000 keep up to 2 decimals
 * without trailing zeros ("5", "2.5").
 */
export function formatAmount(value: number, unit: string): string {
  if (unit === "%") return `${numberText(value)}%`;
  if (unit === "元") {
    const abs = Math.abs(value);
    if (abs >= 1e8) return `${numberText(value / 1e8)} 億元`;
    if (abs >= 1e4) return `${numberText(value / 1e4)} 萬元`;
    return `${numberText(value)} 元`;
  }
  return unit === "" ? numberText(value) : `${numberText(value)} ${unit}`;
}

/** One condition in words. */
export function describeFilter(filter: StrategyFilter): string {
  const { label, unit, min, max, equals } = filter;
  if (equals === true) return `${label}：是`;
  if (equals === false) return `${label}：否`;
  if (min !== null && max !== null) {
    return `${label} 介於 ${formatAmount(min, unit)} 到 ${formatAmount(max, unit)}`;
  }
  if (min !== null) return `${label} 至少 ${formatAmount(min, unit)}`;
  if (max !== null) return `${label} 不超過 ${formatAmount(max, unit)}`;
  return `${label}（沒有設定範圍）`;
}

/** Lists are taken on the last session of a week, so holding N sessions means every N / 5 weeks. */
export function rebalanceEvery(holdSessions: number): string {
  return `每 ${Math.max(1, Math.round(holdSessions / 5))} 週換股一次`;
}

/** "依「法人 60 日買超」由高到低排序，取前 20 檔，每 4 週換股一次" */
export function describeRanking(spec: StrategySpec): string {
  const order = spec.order === "asc" ? "由低到高" : "由高到低";
  return `依「${spec.sort_label}」${order}排序，取前 ${spec.top_n} 檔，${rebalanceEvery(spec.hold_sessions)}`;
}

const UNIVERSE_TEXT: Record<StrategyUniverse, string> = {
  all: "全市場",
  tech: "科技股（半導體、電腦週邊、電子零組件、光電、通信網路、其他電子、電子通路、資訊服務）",
  non_tech: "非科技股",
};

export function describeUniverse(universe: StrategyUniverse | undefined): string {
  return `選股範圍：${UNIVERSE_TEXT[universe ?? "all"]}`;
}

/** "產業：通信網路業、半導體業"; null when the strategy is not limited to any. */
export function describeIndustries(industries: string[] | undefined): string | null {
  return industries?.length ? `產業：${industries.join("、")}` : null;
}

/** True for a finished run whose market filter was read before the lab used the market card's rule. */
export function isOldMarketRule(run: Pick<StrategyRun, "spec" | "result">): boolean {
  return !!run.spec?.market_filter && !!run.result && (run.result.market_rule_version ?? 1) < 2;
}

export const OLD_RULE_NOTE = "這是舊版擇時規則算出的結果，重新送出同樣的條件會用新規則重算。";

/** Presets' scores whose rules were chosen after looking at the history the lab tests on. */
const IN_SAMPLE_SORTS = new Set(["surprise", "chips", "potential"]);

/** Said under the verdict when the test period is the one the ranking was designed on. */
export function inSampleNote(spec: StrategySpec | null): string | null {
  if (!spec) return null;
  const sorts = [spec.sort, spec.market_filter?.otherwise?.sort];
  return sorts.some((sort) => sort && IN_SAMPLE_SORTS.has(sort))
    ? "這組排序條件是看過同一段歷史後才訂的，這個成績會偏樂觀，不能當成獨立驗證。"
    : null;
}

/** The market-timing rule in words; `oldRule` words it as an older stored run applied it. */
export function describeMarketFilter(filter: MarketFilter | null | undefined, oldRule = false): string {
  if (!filter) return "大盤擇時：不使用，每一期都持股";
  const { window, confirm } = filter;
  const instead = filter.otherwise ? "改持防守名單" : "持有現金";
  if (oldRule) {
    return `大盤擇時（舊版規則）：流動股序列連續 ${confirm} 天收在 ${window} 日均線之上才持股，否則${instead}`;
  }
  return `大盤擇時：加權指數連 ${confirm} 日跌破 ${window} 日均線出場、連 ${confirm} 日站上進場；出場期間${instead}`;
}

/** The defensive list in one line. */
export function describeDefence(rule: DefensiveRule): string {
  const conditions = rule.filters.map(describeFilter).join("、") || "沒有篩選條件";
  const order = rule.order === "asc" ? "由低到高" : "由高到低";
  return `防守名單：${UNIVERSE_TEXT[rule.universe]}；${conditions}；依「${rule.sort_label}」${order}排序，取前 ${rule.top_n} 檔`;
}

export const STATUS_TEXT: Record<StrategyStatus, string> = {
  rejected: "提案不合規定，沒有執行",
  queued: "排隊中",
  running: "回測中",
  done: "已完成",
  failed: "回測失敗",
};

export const LEVEL_TEXT: Record<VerdictLevel, string> = {
  pass: "通過",
  weak: "有疑慮",
  fail: "未通過",
  insufficient: "樣本不足",
};

/** CSS tone for a verdict level. */
export function levelTone(level: VerdictLevel): "good" | "warn" | "bad" | "muted" {
  if (level === "pass") return "good";
  if (level === "weak") return "warn";
  if (level === "fail") return "bad";
  return "muted";
}

/** True while the run should be polled again. */
export function isPending(status: StrategyStatus): boolean {
  return status === "queued" || status === "running";
}

/** "+12.34%" / "-5.00%" / "—" for null, undefined or non-finite. Always 2 decimals and an explicit sign. */
export function formatSignedPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return MISSING;
  return `${value < 0 ? "-" : "+"}${Math.abs(value).toFixed(2)}%`;
}

/** 0.6875 -> "69%"; null/undefined/non-finite -> "—". */
export function formatShare(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return MISSING;
  return `${(value * 100).toFixed(0)}%`;
}

const signedRange = (values: number[]): string =>
  `${formatSignedPct(Math.min(...values))} 到 ${formatSignedPct(Math.max(...values))}`;

/** Why the headline figures are averages, in one sentence; null with a single starting week. */
export function describeOffsets(offsets: OffsetResult[] | undefined): string | null {
  if (!offsets || offsets.length < 2) return null;
  return (
    `換股落在哪一週會明顯影響結果，所以上面是 ${offsets.length} 種起始週各回測一次後的平均；` +
    `各起始週的期間報酬是 ${signedRange(offsets.map((o) => o.total_return_pct))}，` +
    `超額報酬 ${signedRange(offsets.map((o) => o.excess_return_pct))}，` +
    `最大回落 ${signedRange(offsets.map((o) => o.max_drawdown_pct))}。`
  );
}

/** What the market filter did: exits and re-entries, or (older runs) periods in cash. */
export function describeTiming(timing: MarketTiming, defended = false): string {
  const { exits, reentries, cash_share: share, periods, cash_periods: cash } = timing;
  if (exits === null || exits === undefined) {
    return `大盤擇時：${periods} 個持有期間中，有 ${cash} 期持有現金。`;
  }
  return (
    `大盤擇時：平均出場 ${numberText(exits)} 次、重新進場 ${numberText(reentries ?? 0)} 次，` +
    (defended ? "不符合期間改持防守名單。" : `持有現金的時間占 ${formatShare(share)}。`)
  );
}
