import type { Level } from "@/lib/api/playbook";
import { formatPrice, formatSigned } from "@/lib/format";

/** Reference prices. They are never part of the rules' win rate, and the heading says so. */
export function LevelsList({ levels }: { levels: Level[] }) {
  if (!levels.length) return null;
  return (
    <section className="pb-section" aria-label="參考價位">
      <h3>參考價位</h3>
      <p className="note">參考，不是規則的一部分，未計入勝率</p>
      <ul className="pb-list">
        {levels.map((level) => (
          <li key={level.key} className="pb-level">
            <span className="pb-level-label">
              {level.label}
              {level.in_rules && <span className="pb-aside">規則</span>}
            </span>
            <span className="num">
              {formatPrice(level.price)} 元
              <span className="pb-aside">{formatSigned(level.change_pct)}%</span>
            </span>
            {level.loss_per_100k !== null && (
              <p className="note pb-level-note">
                買 10 萬元、跌到這個價位，約賠 {formatPrice(Math.round(Math.abs(level.loss_per_100k)))} 元（含來回成本）。
              </p>
            )}
            {level.note && <p className="note pb-level-note">{level.note}</p>}
          </li>
        ))}
      </ul>
    </section>
  );
}
