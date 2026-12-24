"use client";

import type { ReactNode } from "react";
import { PLAYBOOK_STATUS_LABEL, type PlaybookVerdict, type SetupMatch } from "@/lib/api/playbook";
import { shortDate } from "@/lib/format";
import { isEtfSymbol } from "@/lib/symbols";
import { ConditionList } from "./condition-list";
import { HoldingForm } from "./holding-form";
import { LevelsList } from "./levels-list";
import { OddsLine } from "./odds-line";
import { HoldingTag, StatusTag } from "./status-tag";
import type { usePlaybookStock } from "./use-playbook";
import "./playbook.css";

export const RELOAD_FAILED = "已儲存，但最新結果讀取失敗，這張卡片還是舊的內容。";
export const PAST_DATE_NOTE = "這張卡永遠顯示最新，不隨日期變動。";

function Shell({ children, busy = false }: { children: ReactNode; busy?: boolean }) {
  return (
    <section className="card pb-card" aria-label="進出場" aria-busy={busy || undefined}>
      <h2 className="card-title">進出場</h2>
      {children}
    </section>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="pb-section" aria-label={title}>
      <h3>{title}</h3>
      {children}
    </section>
  );
}

const basis = (verdict: PlaybookVerdict) =>
  [
    verdict.as_of && `依 ${shortDate(verdict.as_of)} 收盤`,
    `規則 v${verdict.rulebook.version}`,
    verdict.review_date && `名單依 ${shortDate(verdict.review_date)}`,
  ]
    .filter(Boolean)
    .join(" · ");

const matchText = (match: SetupMatch) => `${match.label}（名單日第 ${match.rank} 名）`;

/** The playbook's answer on one stock (spec 1.2). Every sentence about the rules is the backend's. */
export function VerdictCard({
  verdict,
  pastDate = false,
  onHoldingChanged = () => {},
  reloadError = null,
}: {
  verdict: PlaybookVerdict;
  /** The page is showing an earlier date; this card does not follow it. */
  pastDate?: boolean;
  onHoldingChanged?: () => void;
  /** Fetching again after a saved change failed: what is shown is from before it. */
  reloadError?: string | null;
}) {
  const { holding, entry, exits, rulebook } = verdict;
  const exitConditions = holding ? holding.conditions : exits.conditions;
  const showHolding = holding !== null || !isEtfSymbol(verdict.symbol);
  return (
    <Shell>
      <div className="pb-conclusion">
        <p className="pb-verdict">
          <StatusTag status={verdict.status} />
          {verdict.headline !== PLAYBOOK_STATUS_LABEL[verdict.status] && <strong>{verdict.headline}</strong>}
        </p>
        {holding && (
          <p className="pb-verdict">
            <span className="pb-aside">你持有</span>
            <HoldingTag status={holding.status} />
          </p>
        )}
        <p className="note">{basis(verdict)}</p>
        <OddsLine odds={verdict.odds} state={verdict.odds_state} statsChecked={rulebook.stats_checked} variant="short" />
        {verdict.status_reason && <p className="pb-reason">{verdict.status_reason}</p>}
        {verdict.data_note && <p className="note">{verdict.data_note}</p>}
        {pastDate && <p className="note">{PAST_DATE_NOTE}</p>}
      </div>

      {verdict.avoid.length > 0 && (
        <Section title="避開原因">
          <ul className="pb-bullets">
            {verdict.avoid.map((reason) => (
              <li key={reason.key}>
                <strong>{reason.label}</strong>：{reason.text}
              </li>
            ))}
          </ul>
        </Section>
      )}

      {entry.conditions.length > 0 && (
        <Section title="檢查表">
          <ConditionList conditions={entry.conditions} kind="entry" />
        </Section>
      )}

      <Section title="歷史成績">
        {verdict.setup && <p className="note">{matchText(verdict.setup)}</p>}
        <OddsLine
          odds={verdict.odds}
          state={verdict.odds_state}
          statsChecked={rulebook.stats_checked}
          ignored={verdict.odds_if_market_ignored}
        />
        {verdict.also_matches.length > 0 && (
          <p className="note">也符合：{verdict.also_matches.map(matchText).join("、")}。成績不合併計算。</p>
        )}
      </Section>

      <Section title="進場做法">
        <p>{entry.when_text}</p>
        {entry.valid_until && (
          <p className="note">
            有效到 {shortDate(entry.valid_until)}
            {entry.sessions_left !== null &&
              (entry.sessions_left === 0 ? "（最後一個有效日）" : `，還剩 ${entry.sessions_left} 個交易日`)}
          </p>
        )}
      </Section>

      <Section title="出場條件（任一成立）">
        <ConditionList conditions={exitConditions} kind="exit" />
        <p>{exits.when_text}</p>
        {exits.next_review_text && <p className="note">{exits.next_review_text}</p>}
      </Section>

      <LevelsList levels={verdict.levels} />

      {verdict.contradictions.length > 0 && (
        <Section title="互相矛盾的地方">
          <ul className="pb-bullets">
            {verdict.contradictions.map((item) => (
              <li key={item.key}>{item.text}</li>
            ))}
          </ul>
        </Section>
      )}

      {reloadError && (
        <div role="alert">
          <p className="inline-error">
            {RELOAD_FAILED}（{reloadError}）
          </p>
          <div className="pb-actions">
            <button type="button" className="button small" onClick={onHoldingChanged}>
              重試
            </button>
          </div>
        </div>
      )}
      {showHolding && <HoldingForm symbol={verdict.symbol} holding={holding} onChanged={onHoldingChanged} />}

      {verdict.missing.length > 0 && (
        <p className="note">缺資料：{verdict.missing.map((item) => item.label).join("、")}</p>
      )}
      <p className="note pb-disclaimer">{verdict.disclaimer}</p>
    </Shell>
  );
}

/** The card in every state of its own request, which does not wait for the quant signal. */
export function PlaybookStockCard({
  stock,
  pastDate = false,
}: {
  stock: ReturnType<typeof usePlaybookStock>;
  pastDate?: boolean;
}) {
  const { data, error, loading, reload } = stock;
  if (data) {
    return (
      <VerdictCard
        verdict={data}
        pastDate={pastDate}
        onHoldingChanged={reload}
        reloadError={error?.message ?? null}
      />
    );
  }
  if (loading) {
    return (
      <Shell busy>
        <span className="skeleton line" style={{ width: "55%" }} />
        <span className="skeleton line" style={{ width: "85%" }} />
      </Shell>
    );
  }
  return (
    <Shell>
      <p className="note" role="status">
        {error?.message}
      </p>
      <div className="pb-actions">
        <button type="button" className="button small" onClick={reload}>
          重試
        </button>
      </div>
    </Shell>
  );
}
