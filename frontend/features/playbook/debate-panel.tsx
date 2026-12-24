"use client";

import Link from "next/link";
import { createContext, type KeyboardEvent, type ReactNode, useContext, useId, useRef, useState } from "react";
import {
  type DebateClaim,
  type DebatePreview,
  type DebateResult,
  type DebateSide,
  type Fact,
  PLAYBOOK_STATUS_LABEL,
  type PlaybookDebate,
  type PlaybookStatus,
  type RulingVerdict,
  type TextPart,
} from "@/lib/api/playbook";
import { shortDate } from "@/lib/format";
import {
  AI_NEVER_CHANGES,
  claimLabels,
  claimsTitle,
  INSUFFICIENT,
  NO_CLAIM,
  NONE_ADOPTED,
  NOT_RULED,
  PROBLEM_TEXT,
  relabel,
  RERUN_FAILED,
  RESTART_LABEL,
  RETURNED,
  RULING_LABEL,
  SEE_CARD,
  type SideName,
  START_LABEL,
  statusText,
  viewLabel,
} from "./debate-text";
import { StatusTag } from "./status-tag";
import type { DebateControl } from "./use-debate";
import "./playbook.css";
import "./debate-panel.css";

/** What the debate is about, as today's rule card or the stored debate has it. */
export type RuleConclusion = { status: PlaybookStatus; headline: string };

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
  /** Claim ids to the labels shown for them. */
  labels: ReadonlyMap<string, string>;
  openKey: string | null;
  toggle: (key: string, trigger: HTMLButtonElement) => void;
};

const FactContext = createContext<FactControls>({ facts: new Map(), labels: new Map(), openKey: null, toggle: () => {} });

/** A quoted text fact longer than this is a sentence (market.confirm_rule), not a value. */
const LONG_FACT_CHARS = 12;

/** Punctuation that must not start a line by itself after the small 來源 button. */
const LEADING_PUNCTUATION = /^[。，、；：！？）」』]+/;

/** Text whose numbers are buttons showing where each came from. */
function Parts({ parts, at }: { parts: TextPart[]; at: string }) {
  const controls = useContext(FactContext);
  const factOf = (part: TextPart | undefined) => (part?.fact_id ? controls.facts.get(part.fact_id) : undefined);
  // A button cannot wrap with the sentence around it, so a headline or a sentence stays plain text.
  const isProse = (part: TextPart | undefined) => {
    const fact = factOf(part);
    return !!fact && !!part && (fact.id.startsWith("news.") || (typeof fact.value === "string" && part.text.length > LONG_FACT_CHARS));
  };
  // The punctuation that follows a 來源 button is kept on its line, and taken off the next part.
  const tails = parts.map((part, index) => {
    const next = parts[index + 1];
    return isProse(part) && next && !next.fact_id ? (LEADING_PUNCTUATION.exec(next.text)?.[0] ?? "") : "";
  });
  return parts.map((part, index) => {
    const fact = factOf(part);
    if (!fact) {
      const text = part.fact_id ? part.text : relabel(part.text.slice((tails[index - 1] ?? "").length), controls.labels);
      return <span key={index}>{text}</span>;
    }
    const key = `${at}.${index}`;
    const open = controls.openKey === key;
    const prose = isProse(part);
    const button = (
      <button
        type="button"
        className={prose ? "pbd-source" : "pbd-num"}
        aria-expanded={open}
        onClick={(event) => controls.toggle(key, event.currentTarget)}
      >
        {prose ? "來源" : part.text}
      </button>
    );
    return (
      <span key={index}>
        {prose && part.text}
        {prose ? (
          <span className="pbd-keep">
            {button}
            {tails[index]}
          </span>
        ) : (
          button
        )}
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

/** Holds which fact is open for the claims of one debate. */
function FactScope({
  facts,
  bull,
  bear,
  defaultOpen = null,
  children,
}: {
  facts: Fact[];
  bull: DebateSide;
  bear: DebateSide;
  defaultOpen?: string | null;
  children: ReactNode;
}) {
  const [openKey, setOpenKey] = useState(defaultOpen);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const toggle = (key: string, button: HTMLButtonElement) => {
    trigger.current = openKey === key ? null : button;
    setOpenKey(openKey === key ? null : key);
  };
  return (
    <div
      className="pbd-result"
      onKeyDown={(event) => closeOnEscape(event, trigger.current, () => {
        trigger.current = null;
        setOpenKey(null);
      })}
    >
      <FactContext.Provider
        value={{
          facts: new Map(facts.map((fact) => [fact.id, fact])),
          labels: claimLabels({ bull, bear }),
          openKey,
          toggle,
        }}
      >
        {children}
      </FactContext.Provider>
    </div>
  );
}

const Ruling = ({ verdict }: { verdict: RulingVerdict | null }) => (
  <span className="pb-tag">{verdict ? RULING_LABEL[verdict] : "未裁定"}</span>
);

function Label({ claim }: { claim: DebateClaim }) {
  const { labels } = useContext(FactContext);
  return <strong className="pbd-label">{labels.get(claim.id) ?? claim.id}</strong>;
}

function ReturnedClaim({ claim }: { claim: DebateClaim }) {
  const { labels } = useContext(FactContext);
  return (
    <details className="pb-details">
      <summary>
        {labels.get(claim.id) ?? claim.id}：{RETURNED}（點開看原因）
      </summary>
      <p>
        <Parts parts={claim.parts} at={`${claim.id}.text`} />
      </p>
      <p className="note">
        <Parts parts={claim.reason} at={`${claim.id}.reason`} />
      </p>
      <ul className="pb-bullets note">
        {claim.checks
          .filter((check) => !check.holds)
          .map((check, index) => (
            <li key={index}>{relabel(check.text, labels)}</li>
          ))}
      </ul>
    </details>
  );
}

/** `ruled`: the judge has finished; `shown`: the claim's text is already on screen above. */
function Claim({ claim, ruled, shown }: { claim: DebateClaim; ruled: boolean; shown: boolean }) {
  const { labels } = useContext(FactContext);
  if (claim.status === "returned") return <ReturnedClaim claim={claim} />;
  return (
    <>
      <p>
        <Label claim={claim} /> {shown && <span className="pb-tag">最強</span>}{" "}
        {ruled && <Ruling verdict={claim.verdict} />}{" "}
        {shown ? (
          <span className="note">論點在上面</span>
        ) : (
          <Parts parts={claim.parts} at={`${claim.id}.text`} />
        )}
      </p>
      {claim.reason.length > 0 && (
        <p className="note">
          裁判：
          <Parts parts={claim.reason} at={`${claim.id}.reason`} />
        </p>
      )}
      {ruled && claim.ceiling_note && <p className="note">程式調整：{relabel(claim.ceiling_note, labels)}</p>}
    </>
  );
}

/** The strongest claim, if it passed the check. */
const strongestOf = (side: DebateSide) =>
  side.claims.find((item) => item.id === side.strongest && item.status === "accepted");

const SIDE_MEANS: Record<SideName, string> = { 空方: "看壞或保留", 多方: "看好" };

function Strongest({ name, side }: { name: SideName; side: DebateSide }) {
  const title = `${name}最強理由（${SIDE_MEANS[name]}）`;
  const claim = strongestOf(side);
  const passed = side.claims.some((item) => item.status === "accepted");
  return (
    <section className="pbd-block" aria-label={title}>
      <h4>{title}</h4>
      {claim ? (
        <p>
          <Label claim={claim} /> <Ruling verdict={claim.verdict} />{" "}
          <Parts parts={claim.parts} at={`${claim.id}.text`} />
        </p>
      ) : (
        <p className="note">{side.note ?? (passed ? NONE_ADOPTED : NO_CLAIM)}</p>
      )}
    </section>
  );
}

function Side({ title, name, side, ruled }: { title: string; name: SideName; side: DebateSide; ruled: boolean }) {
  const strongest = ruled ? strongestOf(side)?.id : undefined;
  return (
    <section className="pbd-block" aria-label={title}>
      <h4>{title}</h4>
      {side.note && <p className="note">{side.note}</p>}
      {side.claims.length === 0 && !side.note && <p className="note">{NO_CLAIM}</p>}
      <ul className="pb-list">
        {side.claims.map((claim) => (
          <li key={claim.id}>
            <Claim claim={claim} ruled={ruled} shown={claim.id === strongest} />
          </li>
        ))}
      </ul>
      {side.concede && (
        <p>
          <strong>{name}自己承認的弱點</strong>：
          <Parts parts={side.concede.parts} at={`${name}.concede`} />
        </p>
      )}
    </section>
  );
}

/** A finished debate: what the judge says and each side's best claim, the rest behind one fold. */
export function DebateResultView({
  result,
  status = null,
  outdated = false,
  defaultOpen = null,
}: {
  result: DebateResult;
  /** The rule conclusion the judge looked at; null when it was not stored. */
  status?: PlaybookStatus | null;
  outdated?: boolean;
  defaultOpen?: string | null;
}) {
  const { bull, bear } = result;
  return (
    <FactScope facts={result.facts} bull={bull} bear={bear} defaultOpen={defaultOpen}>
      <section className="pbd-block" aria-label="裁判附註">
        <h4>裁判附註</h4>
        <p>
          <strong className="pbd-view">{viewLabel(result.view, status, outdated)}</strong>
        </p>
        <p>
          <Parts parts={result.summary} at="summary" />
        </p>
      </section>
      {result.watch_items.length > 0 && (
        <section className="pbd-block" aria-label="接下來留意">
          <h4>接下來留意</h4>
          <ul className="pb-bullets">
            {result.watch_items.map((item, index) => (
              <li key={index}>
                <Parts parts={item.parts} at={`watch${index}`} />
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="pbd-sides">
        <Strongest name="空方" side={bear} />
        <Strongest name="多方" side={bull} />
      </div>
      {bull.claims.length + bear.claims.length > 0 && (
        // Dissent from the rules is the rare case worth reading in full.
        <details className="pb-details pbd-all" open={result.view !== "agree"}>
          <summary>{claimsTitle(result)}</summary>
          <div className="pbd-sides">
            <Side title="空方逐條論點" name="空方" side={bear} ruled />
            <Side title="多方逐條論點" name="多方" side={bull} ruled />
          </div>
        </details>
      )}
    </FactScope>
  );
}

/** Both sides' checked claims while the judge is still working. */
function PreviewView({ preview }: { preview: DebatePreview }) {
  const { bull, bear, facts } = preview;
  return (
    <FactScope facts={facts} bull={bull} bear={bear}>
      <p className="pbd-pending">雙方論點已通過查核，{NOT_RULED}。</p>
      <div className="pbd-sides">
        <Side title={`空方論點（${SIDE_MEANS.空方}）`} name="空方" side={bear} ruled={false} />
        <Side title={`多方論點（${SIDE_MEANS.多方}）`} name="多方" side={bull} ruled={false} />
      </div>
    </FactScope>
  );
}

function RuleLine({ rule, past }: { rule: RuleConclusion; past: boolean }) {
  return (
    <p className="pbd-rule">
      {past ? "當時的規則結論：" : "規則結論："}
      <StatusTag status={rule.status} />
      {rule.headline !== PLAYBOOK_STATUS_LABEL[rule.status] && <strong>{rule.headline}</strong>}
    </p>
  );
}

function Outdated({ debate }: { debate: PlaybookDebate }) {
  const changes = debate.changes ?? [];
  return (
    <div className="pbd-notice">
      <p>這是 {shortDate(debate.as_of)} 的辯論，之後有更新</p>
      {changes.length > 0 && (
        <ul className="pb-bullets">
          {changes.map((change) => (
            <li key={change}>{change}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The bull/bear debate on one stock. Its errors stay here: the rule card never depends on it. */
export function DebatePanel({
  debate: control,
  rule = null,
  cardHref,
}: {
  debate: DebateControl;
  /** Today's conclusion from the rule card, when it has loaded. */
  rule?: RuleConclusion | null;
  /** Where the rule card is, when it is not on the same page. */
  cardHref?: string;
}) {
  const { debate, loaded, sending, problem, loadError, timedOut, start, refresh } = control;
  const statusLine = useRef<HTMLParagraphElement>(null);
  const insufficientId = useId();
  const running = debate?.status === "running";
  const result = debate?.status === "done" ? debate.result : null;
  const outdated = result !== null && debate?.outdated === true;
  // Today's conclusion says nothing about an earlier debate; only a stored one does.
  const about: RuleConclusion | null = result?.rule ?? (outdated ? null : rule);
  // Not on "quota": the limit resets while the tab stays open, and a refusal costs nothing.
  const blocked = problem?.kind === "closed";
  const insufficient = rule?.status === "insufficient";
  const canStart = loaded && (!result || outdated) && (!running || timedOut);
  return (
    <div className="pbd">
      {about && <RuleLine rule={about} past={outdated} />}
      <p className="note">{AI_NEVER_CHANGES}</p>
      {/* Always the same element, so a screen reader hears its changes and focus can stay on it. */}
      <p ref={statusLine} className="pbd-status" role="status" tabIndex={-1}>
        {statusText(control, about?.status ?? null)}
      </p>
      {running && !timedOut && !debate.preview && <p className="note">可以先離開，回來會接著看。</p>}
      {loadError && (!running || timedOut) && (
        <p className="pbd-notice" role="alert">
          辯論結果讀取失敗：{loadError}
        </p>
      )}
      {/* Only the server knows whether the quota came back, so its reason is shown as it is. */}
      {debate?.error && (debate.status === "failed" || outdated) && (
        <p className="pbd-notice" role="alert">
          {outdated && RERUN_FAILED}
          {debate.error}
        </p>
      )}
      {debate && outdated && <Outdated debate={debate} />}
      {problem && (
        <p className="pbd-notice" role="alert">
          {PROBLEM_TEXT[problem.kind](problem.message)}
        </p>
      )}
      <div className="pb-actions">
        {((running && timedOut) || (loadError && !running) || problem?.kind === "unknown") && (
          <button type="button" className="button small" onClick={refresh}>
            再查一次
          </button>
        )}
        {canStart && (
          <button
            type="button"
            className="button small pbd-start"
            disabled={sending || blocked || insufficient}
            aria-describedby={insufficient ? insufficientId : undefined}
            onClick={() => {
              // The button goes away once the run starts; focus moves on before that.
              statusLine.current?.focus();
              start();
            }}
          >
            {sending ? "送出中…" : outdated ? RESTART_LABEL : START_LABEL}
          </button>
        )}
      </div>
      {canStart && insufficient && (
        <p id={insufficientId} className="note">
          {INSUFFICIENT}
        </p>
      )}
      {running && debate.preview && <PreviewView key={debate.id} preview={debate.preview} />}
      {/* Keyed so an open fact or fold never carries over to another debate. */}
      {debate && result && (
        <DebateResultView
          key={`${debate.id} ${debate.started_at}`}
          result={result}
          status={about?.status ?? null}
          outdated={outdated}
        />
      )}
      {(result || running) && (
        <p className="note">{cardHref ? <Link href={cardHref}>{SEE_CARD}</Link> : SEE_CARD}</p>
      )}
      {debate && <p className="note">{debate.disclaimer}</p>}
    </div>
  );
}
