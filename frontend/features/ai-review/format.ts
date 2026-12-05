// Labels and small helpers shared by the AI review (AI 成績單) components.
import type { AdviceKind, AdviceOutcome, AdviceStance, ReviewRecord } from "@/lib/api/ai-review";
import { actionCopy, regimeGloss, stanceCopy, type Tone } from "@/lib/copy";
import { formatSigned } from "@/lib/format";

export const KIND_LABEL: Record<AdviceKind, string> = {
  guide: "AI 判讀",
  debate: "多空辯論",
  proposal: "交易提案",
};

export type GroupField = "kind" | "prompt_version" | "regime" | "stance";

export const GROUP_TITLE: Record<GroupField, string> = {
  kind: "依建議類型",
  prompt_version: "依提示詞版本",
  regime: "依市場狀態",
  stance: "依 AI 立場",
};

const lookup = (table: Record<string, string>, key: string) => table[key] ?? key;

/** Display name of a scorecard group key; unknown keys are shown as they are. */
export function groupLabel(field: GroupField, key: string): string {
  if (key === "unknown") return "未標示";
  if (field === "kind") return lookup(KIND_LABEL, key);
  if (field === "regime") return lookup(regimeGloss, key);
  if (field === "stance") return stanceLabel(key);
  return key;
}

export const stanceLabel = (stance: string | null): string =>
  stance ? (stanceCopy[stance as AdviceStance]?.label ?? stance) : "未標示";

export const stanceTone = (stance: string | null): Tone =>
  stance ? (stanceCopy[stance as AdviceStance]?.tone ?? "flat") : "flat";

export const signalLabel = (action: string | null): string =>
  action ? (actionCopy[action as keyof typeof actionCopy]?.label ?? action) : "—";

/** 0.625 -> "62.5%"; null -> "—". */
export const formatRate = (rate: number | null | undefined): string =>
  rate === null || rate === undefined ? "—" : `${(rate * 100).toFixed(1)}%`;

/** 1.234 -> "+1.23%"; null -> "—". The value is already a percentage. */
export const formatPctValue = (value: number | null | undefined, digits = 2): string =>
  value === null || value === undefined ? "—" : `${formatSigned(value, digits)}%`;

export const outcomeAt = (record: ReviewRecord, horizon: number): AdviceOutcome | undefined =>
  record.outcomes.find((outcome) => outcome.horizon === horizon);

/** +1 the advice expected a rise, -1 a fall, 0 no side, null unknown (same as the API). */
export function stanceDirection(stance: string | null): 1 | -1 | 0 | null {
  if (stance === "bullish") return 1;
  if (stance === "bearish" || stance === "cautious") return -1;
  if (stance === "neutral") return 0;
  return null;
}

export type Verdict = "hit" | "miss" | "open" | "none";

/**
 * How one outcome reads against the advice: "open" while the window is running, "none"
 * when the advice took no side, otherwise whether the stock moved the advised way.
 */
export function verdict(stance: string | null, outcome: AdviceOutcome | undefined): Verdict {
  const direction = stanceDirection(stance);
  if (!outcome || !direction) return "none";
  if (!outcome.final) return "open";
  return direction * outcome.return_pct > 0 ? "hit" : "miss";
}

export const VERDICT_LABEL: Record<Verdict, string> = {
  hit: "方向正確",
  miss: "方向錯誤",
  open: "進行中",
  none: "—",
};
