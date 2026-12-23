"use client";

import Link from "next/link";
import { OddsLine } from "@/features/playbook/odds-line";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import { getPlaybookRules, type RulebookStatus, type RulebookView, type RulesResponse } from "@/lib/api/playbook";
import { formatSigned } from "@/lib/format";
import { Resource } from "./playbook-page";

export const RULEBOOK_STATUS_LABEL: Record<RulebookStatus, string> = {
  active: "啟用中",
  shadow: "試跑中",
  retired: "已退役",
};

const STATUS_ORDER = Object.keys(RULEBOOK_STATUS_LABEL);

/** Active first, then on trial, then retired; newer versions before older ones. */
export const sortRulebooks = (rulebooks: RulebookView[]) =>
  [...rulebooks].sort(
    (a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || b.version - a.version,
  );

const loadRules = (_key: string, signal: AbortSignal) => getPlaybookRules({ signal });

export const useRulebooks = () => usePlaybookResource("rules", loadRules);

/**
 * The records of every rulebook side by side, so the trade-off between winning often and
 * earning more per trade can be seen. The group of numbers comes from `OddsLine`; the worst
 * trade is shown beside it.
 */
function Comparison({ rulebooks }: { rulebooks: RulebookView[] }) {
  return (
    <section className="card pbp-card" aria-label="成績比較">
      <h2 className="card-title">成績比較</h2>
      <p className="note">勝率高的規則，每筆賺的不一定多；請一起看賺賠比、每筆平均、中位數、持有天數與最差一筆。持有天數不同，每筆平均不能直接比大小。</p>
      <div className="pbp-compare">
        {rulebooks.flatMap((rulebook) =>
          rulebook.setups.map((setup) => {
            const set = rulebook.odds_by_setup[setup.key];
            const odds = set?.normal ?? null;
            const title = `${rulebook.label}｜${setup.label}`;
            return (
              <section key={`${rulebook.id}@${rulebook.version}|${setup.key}`} className="pbp-column" aria-label={title}>
                <h3>{title}</h3>
                <p>
                  <span className="pb-tag">{RULEBOOK_STATUS_LABEL[rulebook.status]}</span>
                </p>
                {odds && <p className="num">最差一筆 {formatSigned(odds.worst_pct)}%</p>}
                <OddsLine
                  odds={odds}
                  state={set ? "insufficient" : "computing"}
                  statsChecked={rulebook.stats_checked}
                  ignored={set?.market_ignored ?? null}
                />
              </section>
            );
          }),
        )}
      </div>
    </section>
  );
}

function Rulebook({ rulebook }: { rulebook: RulebookView }) {
  return (
    <section className="card pbp-card" aria-label={rulebook.label}>
      <div className="pb-item-head">
        <h2 className="card-title">{rulebook.label}</h2>
        <span className="pb-tag">{RULEBOOK_STATUS_LABEL[rulebook.status]}</span>
      </div>
      <p className="note">
        版本 v{rulebook.version} · 訂定日 {rulebook.designed_on} · 啟用日 {rulebook.active_since ?? "尚未啟用"}
      </p>
      <ul className="pb-bullets">
        {rulebook.plain_text.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </section>
  );
}

export function RulesView({ data }: { data: RulesResponse }) {
  const rulebooks = sortRulebooks(data.rulebooks);
  return (
    <>
      <Comparison rulebooks={rulebooks} />
      {rulebooks.map((rulebook) => (
        <Rulebook key={`${rulebook.id}@${rulebook.version}`} rulebook={rulebook} />
      ))}
      <p>
        <Link href="/backtest" className="button small">
          自己用回測頁驗證想法
        </Link>
      </p>
      <p className="note">{data.disclaimer}</p>
    </>
  );
}

export function RulesTab() {
  const { data, error, reload } = useRulebooks();
  return (
    <Resource data={data} error={error} reload={reload}>
      {(rules) => <RulesView data={rules} />}
    </Resource>
  );
}
