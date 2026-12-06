import type { StrategyRunSummary } from "@/lib/api/strategy-lab-types";
import { formatSignedPct, LEVEL_TEXT, levelTone, STATUS_TEXT } from "./describe";

/** Goals longer than this are cut and followed by an ellipsis in the list. */
const GOAL_CUT = 24;

/** The title shown for a run: its name, else the goal cut short, else a placeholder. */
export function runTitle(item: StrategyRunSummary): string {
  if (item.name) return item.name;
  const goal = item.goal.trim();
  if (!goal) return "（未命名）";
  return goal.length > GOAL_CUT ? `${goal.slice(0, GOAL_CUT)}…` : goal;
}

/** The run time in Taipei time as "MM/DD HH:mm"; "—" when the value is not a date. */
export function formatRunTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const parts = new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);
  const value = (type: string): string => parts.find((part) => part.type === type)?.value ?? "";
  // Some locales roll midnight over to 24; the list wants 00.
  const hour = value("hour") === "24" ? "00" : value("hour");
  return `${value("month")}/${value("day")} ${hour}:${value("minute")}`;
}

/** Red for a positive excess, green for a negative one, plain for zero. */
function excessTone(value: number): string {
  if (value > 0) return "tone-up";
  if (value < 0) return "tone-down";
  return "tone-flat";
}

/** The user's past strategy runs, newest first; clicking one opens it. */
export function StrategyRunList({
  items,
  selectedId,
  onSelect,
}: {
  items: StrategyRunSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (items.length === 0) {
    return <p className="note lab-history-empty">還沒有測試過任何策略。</p>;
  }
  return (
    <ul className="lab-history" aria-label="測試過的策略">
      {items.map((item) => {
        const tone = item.level ? levelTone(item.level) : "muted";
        const badge = item.level ? LEVEL_TEXT[item.level] : STATUS_TEXT[item.status];
        const excess = item.excess_return_pct;
        return (
          <li key={item.id}>
            <button
              type="button"
              className="lab-history-item"
              aria-current={item.id === selectedId ? "true" : undefined}
              onClick={() => onSelect(item.id)}
            >
              <span className="lab-history-name">{runTitle(item)}</span>
              <span className={`lab-badge lab-badge-${tone}`}>{badge}</span>
              {typeof excess === "number" && Number.isFinite(excess) && (
                <span className="num lab-history-excess">
                  超額{" "}
                  <span className={excessTone(excess)}>{formatSignedPct(excess)}</span>
                </span>
              )}
              <time className="lab-history-time" dateTime={item.created_at}>
                {formatRunTime(item.created_at)}
              </time>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
