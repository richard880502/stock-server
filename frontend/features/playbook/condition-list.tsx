import type { Condition } from "@/lib/api/playbook";
import { type ConditionKind, ConditionTag } from "./status-tag";

/** The rulebook's conditions, each with where it stands now. All words come from the backend. */
export function ConditionList({ conditions, kind }: { conditions: Condition[]; kind: ConditionKind }) {
  if (!conditions.length) return null;
  return (
    <ul className="pb-list">
      {conditions.map((item) => (
        <li key={item.key} className="pb-item">
          <div className="pb-item-head">
            <ConditionTag status={item.status} kind={kind} />
            <strong>{item.label}</strong>
            {!item.in_stats && <span className="pb-aside">未計入勝率</span>}
          </div>
          <dl className="pb-facts">
            <div>
              <dt>現在</dt>
              <dd>{item.actual_text}</dd>
            </div>
            <div>
              <dt>{kind === "exit" ? "觸發條件" : "門檻"}</dt>
              <dd>{item.required_text}</dd>
            </div>
          </dl>
          {item.needed_text && <p className="note">{item.needed_text}</p>}
        </li>
      ))}
    </ul>
  );
}
