"use client";

import { type KeyboardEvent, useRef, useState } from "react";
import type {
  DebateClaim,
  DebateResult,
  DebateSide,
  DebateStage,
  DebateView,
  Fact,
  PlaybookDebate,
  RulingVerdict,
  TextPart,
} from "@/lib/api/playbook";
import { shortDate } from "@/lib/format";
import type { DebateControl, DebateProblem } from "./use-debate";
import "./playbook.css";
import "./debate-panel.css";

export const AI_NEVER_CHANGES = "AI 意見不會改變上面的規則結論。";
export const START_LABEL = "請多空雙方用上面的數字辯一次（用 1 次額度，失敗不扣）";
export const TIMED_OUT = "超過 10 分鐘還沒完成，先停止自動更新。";
export const NOT_FINISHED = "這次辯論沒有完成。";
export const NO_CLAIM = "這一方提不出通過查核的理由。";
export const RETURNED = "引用不符，已退回";

export const VIEW_LABEL: Record<DebateView, string> = {
  agree: "同意規則結論",
  caution: "有保留",
  disagree: "不同意",
};

export const RULING_LABEL: Record<RulingVerdict, string> = {
  stands: "成立",
  weak: "薄弱",
  rejected: "不採用",
};

export const PROBLEM_TEXT: Record<DebateProblem["kind"], (message: string) => string> = {
  closed: () => "辯論功能尚未開放。",
  quota: (message) => `今天的額度用完了：${message}`,
  llm: () => "LLM 尚未設定，目前無法辯論；沒有扣額度。",
  unavailable: (message) => message,
  other: (message) => `沒有送出：${message}`,
};

const STAGES: { stage: DebateStage; label: string }[] = [
  { stage: "arguing", label: "立論中" },
  { stage: "checking", label: "查核引用" },
  { stage: "judging", label: "裁判中" },
];

/** Escape closes the open fact and hands focus back to the number that opened it. */
export function closeOnEscape(
  event: Pick<KeyboardEvent, "key" | "preventDefault" | "stopPropagation">,
  trigger: { focus: () => void } | null,
  close: () => void,
) {
  if (event.key !== "Escape" || !trigger) return;
  // Inside the watchlist drawer, the same key would otherwise close the whole dialog.
  event.preventDefault();
  event.stopPropagation();
  close();
  trigger.focus();
}

type FactControls = {
  facts: ReadonlyMap<string, Fact>;
  openKey: string | null;
  toggle: (key: string, trigger: HTMLButtonElement) => void;
};

/** Text whose numbers are buttons showing where each came from. */
function Parts({ parts, at, controls }: { parts: TextPart[]; at: string; controls: FactControls }) {
  return parts.map((part, index) => {
    const fact = part.fact_id ? controls.facts.get(part.fact_id) : undefined;
    if (!fact) return <span key={index}>{part.text}</span>;
    const key = `${at}.${index}`;
    const open = controls.openKey === key;
    return (
      <span key={index}>
        <button
          type="button"
          className="pbd-num"
          aria-expanded={open}
          onClick={(event) => controls.toggle(key, event.currentTarget)}
        >
          {part.text}
        </button>
        {open && (
          <span className="pbd-fact" role="note">
            <strong>{fact.label}</strong>：{fact.text}
            <br />
            來源：{fact.source}・日期：{fact.as_of}
          </span>
        )}
      </span>
    );
  });
}

const Ruling = ({ verdict }: { verdict: RulingVerdict | null }) => (
  <span className="pb-tag">{verdict ? RULING_LABEL[verdict] : "未裁定"}</span>
);

function Claim({ claim, controls }: { claim: DebateClaim; controls: FactControls }) {
  if (claim.status === "returned") {
    return (
      <li>
        <details className="pb-details">
          <summary>{RETURNED}（{claim.id}，點開看原因）</summary>
          <p>
            <Parts parts={claim.parts} at={`${claim.id}.text`} controls={controls} />
          </p>
          <p className="note">
            <Parts parts={claim.reason} at={`${claim.id}.reason`} controls={controls} />
          </p>
          <ul className="pb-bullets note">
            {claim.checks
              .filter((check) => !check.holds)
              .map((check, index) => (
                <li key={index}>{check.text}</li>
              ))}
          </ul>
        </details>
      </li>
    );
  }
  return (
    <li>
      <p>
        <Ruling verdict={claim.verdict} /> <Parts parts={claim.parts} at={`${claim.id}.text`} controls={controls} />
      </p>
      {claim.reason.length > 0 && (
        <p className="note">
          裁判：
          <Parts parts={claim.reason} at={`${claim.id}.reason`} controls={controls} />
        </p>
      )}
    </li>
  );
}

function Strongest({ title, side, controls }: { title: string; side: DebateSide; controls: FactControls }) {
  const claim = side.claims.find((item) => item.id === side.strongest && item.status === "accepted");
  return (
    <section className="pbd-block" aria-label={title}>
      <h4>{title}</h4>
      {claim ? (
        <p>
          <Ruling verdict={claim.verdict} /> <Parts parts={claim.parts} at={`top.${claim.id}`} controls={controls} />
        </p>
      ) : (
        <p className="note">{side.note ?? NO_CLAIM}</p>
      )}
    </section>
  );
}

function Side({ title, name, side, controls }: { title: string; name: string; side: DebateSide; controls: FactControls }) {
  return (
    <section className="pbd-block" aria-label={title}>
      <h4>{title}</h4>
      {side.note && <p className="note">{side.note}</p>}
      <ul className="pb-list">
        {side.claims.map((claim) => (
          <Claim key={claim.id} claim={claim} controls={controls} />
        ))}
      </ul>
      {side.concede && (
        <p>
          <strong>{name}自己承認的弱點</strong>：
          <Parts parts={side.concede.parts} at={`${name}.concede`} controls={controls} />
        </p>
      )}
    </section>
  );
}

/** A finished debate, in the order of spec 1.4. */
export function DebateResultView({ result, defaultOpen = null }: { result: DebateResult; defaultOpen?: string | null }) {
  const [openKey, setOpenKey] = useState(defaultOpen);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const controls: FactControls = {
    facts: new Map(result.facts.map((fact) => [fact.id, fact])),
    openKey,
    toggle: (key, button) => {
      trigger.current = openKey === key ? null : button;
      setOpenKey(openKey === key ? null : key);
    },
  };
  return (
    <div
      className="pbd-result"
      onKeyDown={(event) => closeOnEscape(event, trigger.current, () => {
        trigger.current = null;
        setOpenKey(null);
      })}
    >
      <section className="pbd-block" aria-label="裁判附註">
        <h4>裁判附註</h4>
        <p>
          <span className="pb-tag">{VIEW_LABEL[result.view]}</span>{" "}
          <Parts parts={result.summary} at="summary" controls={controls} />
        </p>
      </section>
      <Strongest title="反方最強理由" side={result.bear} controls={controls} />
      <Strongest title="正方最強理由" side={result.bull} controls={controls} />
      <Side title="反方逐條論點" name="反方" side={result.bear} controls={controls} />
      <Side title="正方逐條論點" name="正方" side={result.bull} controls={controls} />
      {result.watch_items.length > 0 && (
        <section className="pbd-block" aria-label="接下來留意">
          <h4>接下來留意</h4>
          <ul className="pb-bullets">
            {result.watch_items.map((item, index) => (
              <li key={index}>
                <Parts parts={item.parts} at={`watch${index}`} controls={controls} />
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function Progress({ stage }: { stage: DebateStage }) {
  return (
    <div role="status">
      <ol className="pbd-stages" aria-label="辯論進度">
        {STAGES.map((item) => (
          <li key={item.stage} aria-current={item.stage === stage ? "step" : undefined}>
            {item.label}
          </li>
        ))}
      </ol>
      <p className="note">可以先離開，回來會接著看。</p>
    </div>
  );
}

function Outcome({ debate }: { debate: PlaybookDebate }) {
  if (debate.status === "done" && debate.result) {
    return (
      <>
        <p className="note">{shortDate(debate.as_of)} 已辯過，不用額度</p>
        {/* Keyed so an open fact never carries over to another debate. */}
        <DebateResultView key={debate.id} result={debate.result} />
      </>
    );
  }
  // Only the server knows whether the quota came back (a run cut off by a restart may not be
  // refunded), so the panel never claims it.
  return (
    <p className="pbd-notice" role="alert">
      {debate.error || NOT_FINISHED}
    </p>
  );
}

/** The bull/bear debate on one stock. Its errors stay here: the rule card never depends on it. */
export function DebatePanel({ debate: control }: { debate: DebateControl }) {
  const { debate, loaded, sending, problem, loadError, timedOut, start, refresh } = control;
  const running = debate?.status === "running";
  const done = debate?.status === "done" && Boolean(debate.result);
  const blocked = problem?.kind === "closed" || problem?.kind === "quota";
  return (
    <div className="pbd" aria-busy={(!loaded && !loadError) || sending || (running && !timedOut) || undefined}>
      <p className="pbd-fixed">{AI_NEVER_CHANGES}</p>
      {!loaded && !loadError && <p className="note">讀取辯論結果中…</p>}
      {loadError && (!running || timedOut) && (
        <p className="pbd-notice" role="alert">
          辯論結果讀取失敗：{loadError}
        </p>
      )}
      {debate && running && !timedOut && <Progress stage={debate.stage} />}
      {running && timedOut && (
        <p className="pbd-notice" role="status">
          {TIMED_OUT}
        </p>
      )}
      {debate && !running && <Outcome debate={debate} />}
      {problem && (
        <p className="pbd-notice" role="alert">
          {PROBLEM_TEXT[problem.kind](problem.message)}
        </p>
      )}
      <div className="pb-actions">
        {((running && timedOut) || (loadError && !running)) && (
          <button type="button" className="button small" onClick={refresh}>
            再查一次
          </button>
        )}
        {loaded && !done && (!running || timedOut) && (
          <button type="button" className="button small pbd-start" disabled={sending || blocked} onClick={start}>
            {sending ? "送出中…" : START_LABEL}
          </button>
        )}
      </div>
      {debate && <p className="note">{debate.disclaimer}</p>}
    </div>
  );
}
