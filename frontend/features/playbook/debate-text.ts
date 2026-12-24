/** The words of the debate panel, and the small rules that pick them. */
import type { DebateResult, DebateSide, DebateView, PlaybookDebate, PlaybookStatus, RulingVerdict } from "@/lib/api/playbook";
import type { DebateProblem, DebateState } from "./use-debate";

export const AI_NEVER_CHANGES = "AI 意見不會改變規則結論。";
export const SEE_CARD = "大盤與歷史成績請看規則卡。";
export const START_LABEL = "請多空雙方辯一次（用 1 次額度，失敗不扣）";
export const RESTART_LABEL = "用最新資料再辯一次（用 1 次額度，失敗不扣）";
export const NOT_STARTED = "這檔還沒有辯論；開始後通常約 20 秒。";
export const TIMED_OUT = "等了超過 4 分鐘還沒完成，先停止自動更新。";
export const SLOWER = "比平常久，仍在等模型回覆";
export const NOT_FINISHED = "這次辯論沒有完成。";
/** Goes before the reason when the newest run failed and an earlier debate is still shown. */
export const RERUN_FAILED = "剛才重新辯論沒有完成：";
export const NO_CLAIM = "這一方提不出通過查核的理由。";
export const NONE_ADOPTED = "這一方通過查核的論點都沒有被採用，原因在逐條論點裡。";
export const RETURNED = "引用不符，已退回";
export const NOT_RULED = "裁判還沒裁定";
export const INSUFFICIENT = "名單資料還不齊，補齊後再辯比較有用。";

const VIEW_LABEL: Record<DebateView, string> = {
  agree: "同意規則結論",
  caution: "有保留",
  disagree: "不同意",
};

/** The rules have no conclusion on an unlisted stock, so "agree" would agree with nothing. */
export function viewLabel(view: DebateView, status: PlaybookStatus | null, outdated = false): string {
  if (view !== "agree") return VIEW_LABEL[view];
  if (status === "not_listed") return "規則對這檔沒有進場結論";
  // Older rows did not store the conclusion, and there may have been none to agree with.
  if (outdated && status === null) return "裁判當時沒有提出異議";
  return outdated ? "同意當時的規則結論" : VIEW_LABEL.agree;
}

export const RULING_LABEL: Record<RulingVerdict, string> = {
  stands: "成立",
  weak: "薄弱",
  rejected: "不採用",
};

export const PROBLEM_TEXT: Record<DebateProblem["kind"], (message: string) => string> = {
  closed: () => "辯論功能尚未開放。",
  quota: (message) => message,
  llm: () => "LLM 尚未設定，目前無法辯論；沒有扣額度。",
  unavailable: (message) => message,
  checking: () => "沒有收到回覆，正在確認辯論有沒有開始…",
  unknown: () => "沒有收到回覆，還不確定辯論有沒有開始；連線恢復後請按「再查一次」。",
  other: (message) => `沒有送出：${message}`,
};

export type SideName = "空方" | "多方";

/** Claim id to the label on screen: "S1" is 「空方 1」, "B2" is 「多方 2」. */
export function claimLabels({ bull, bear }: { bull: DebateSide; bear: DebateSide }): ReadonlyMap<string, string> {
  const named = (name: SideName, side: DebateSide) =>
    side.claims.map((claim, index) => [claim.id, `${name} ${index + 1}`] as const);
  return new Map([...named("空方", bear), ...named("多方", bull)]);
}

/**
 * Replaces claim ids in prose with their labels. An id counts only as a whole run of letters and
 * digits, the backend's own boundary rule (`(?<![A-Za-z0-9])ID(?![A-Za-z0-9])`), written without
 * a lookbehind because Safari before 16.4 cannot parse one.
 */
export function relabel(text: string, labels: ReadonlyMap<string, string>): string {
  return text.replace(/(\s*)([A-Za-z0-9]+)(\s*)/g, (match, before: string, word: string, after: string, at: number) => {
    const label = labels.get(word);
    if (!label) return match;
    const next = text[at + match.length];
    // The label starts in Chinese and ends in a digit: a space only belongs after it.
    const gap = next === undefined ? after : /\p{Script=Han}/u.test(next) ? " " : after;
    return `${at === 0 ? before : ""}${label}${gap}`;
  });
}

function tally(name: SideName, side: DebateSide): string {
  if (side.claims.length === 0) return `${name}沒有論點`;
  const count = (test: (claim: DebateSide["claims"][number]) => boolean, label: string) => {
    const n = side.claims.filter(test).length;
    return n > 0 ? [`${n} 條${label}`] : [];
  };
  const accepted = (verdict: RulingVerdict | null) => (claim: DebateSide["claims"][number]) =>
    claim.status === "accepted" && claim.verdict === verdict;
  return `${name}：${[
    ...count(accepted("stands"), RULING_LABEL.stands),
    ...count(accepted("weak"), RULING_LABEL.weak),
    ...count(accepted("rejected"), RULING_LABEL.rejected),
    ...count(accepted(null), "未裁定"),
    ...count((claim) => claim.status === "returned", "退回"),
  ].join("、")}`;
}

export const claimsTitle = ({ bull, bear }: Pick<DebateResult, "bull" | "bear">) =>
  `看全部 ${bull.claims.length + bear.claims.length} 條論點（${tally("空方", bear)}；${tally("多方", bull)}）`;

const TAIPEI = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Taipei",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** "12/23 20:01", Taipei time. */
export function taipeiTime(iso: string): string {
  const parts = Object.fromEntries(TAIPEI.formatToParts(new Date(iso)).map((part) => [part.type, part.value]));
  return `${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;
}

const STAGE_TEXT: Record<PlaybookDebate["stage"], string> = {
  arguing: "立論中（1/3），通常約 20 秒",
  checking: "查核引用（2/3）",
  judging: "裁判中（3/3）",
  done: "裁判中（3/3）",
};

/** The one status line of the panel; a screen reader hears it whenever the text changes. */
export function statusText(
  { debate, loaded, loadError, sending, timedOut, slow }: Omit<DebateState, "open" | "problem">,
  status: PlaybookStatus | null,
): string {
  if (sending) return "送出中…";
  if (debate?.status === "running") {
    if (timedOut) return TIMED_OUT;
    return `${STAGE_TEXT[debate.stage]}${slow ? `。${SLOWER}` : ""}`;
  }
  if (debate?.status === "done" && debate.result) {
    const label = viewLabel(debate.result.view, status, debate.outdated);
    const at = debate.finished_at ? taipeiTime(debate.finished_at) : null;
    if (debate.outdated) return `上次辯論：${label}${at ? `（${at} 完成）` : ""}`;
    return `辯論完成：${label}（${at ? `${at}，` : ""}再看不用額度）`;
  }
  if (debate) return NOT_FINISHED;
  if (loadError) return "目前讀不到辯論結果。";
  return loaded ? NOT_STARTED : "讀取辯論結果中…";
}
