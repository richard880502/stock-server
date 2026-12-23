import {
  type ConditionStatus,
  HOLDING_STATE_LABEL,
  type HoldingState,
  PLAYBOOK_STATUS_LABEL,
  type PlaybookStatus,
} from "@/lib/api/playbook";
import "./playbook.css";

/**
 * States are told by words and a mark, in neutral colours: red and green mean price direction
 * in Taiwan and must not read as "good" or "bad" here.
 */
function Tag({ mark, strong = false, dashed = false, label }: { mark: string; strong?: boolean; dashed?: boolean; label: string }) {
  return (
    <span className={`pb-tag${strong ? " is-strong" : ""}${dashed ? " is-dashed" : ""}`}>
      <span aria-hidden="true">{mark}</span>
      {label}
    </span>
  );
}

const STATUS_MARK: Record<PlaybookStatus, string> = {
  enter: "●",
  wait: "◐",
  avoid: "✕",
  not_listed: "○",
  insufficient: "？",
};

export function StatusTag({ status }: { status: PlaybookStatus }) {
  return (
    <Tag
      mark={STATUS_MARK[status]}
      label={PLAYBOOK_STATUS_LABEL[status]}
      strong={status === "enter"}
      dashed={status === "not_listed" || status === "insufficient"}
    />
  );
}

const HOLDING_MARK: Record<HoldingState, string> = { hold: "●", watch: "！", exit: "✕" };

export function HoldingTag({ status }: { status: HoldingState }) {
  return <Tag mark={HOLDING_MARK[status]} label={HOLDING_STATE_LABEL[status]} strong={status === "exit"} />;
}

/** "pass" means the sentence holds; on an exit condition that is a trigger, not a success. */
const CONDITION_WORDS = {
  entry: { pass: "符合", fail: "未符合", unknown: "無資料" },
  exit: { pass: "已觸發", fail: "未觸發", unknown: "無資料" },
} as const;

export type ConditionKind = keyof typeof CONDITION_WORDS;

const CONDITION_MARK: Record<ConditionKind, Record<ConditionStatus, string>> = {
  entry: { pass: "✓", fail: "✕", unknown: "？" },
  exit: { pass: "！", fail: "－", unknown: "？" },
};

export function ConditionTag({ status, kind }: { status: ConditionStatus; kind: ConditionKind }) {
  return (
    <Tag
      mark={CONDITION_MARK[kind][status]}
      label={CONDITION_WORDS[kind][status]}
      strong={kind === "exit" && status === "pass"}
      dashed={status === "unknown"}
    />
  );
}
