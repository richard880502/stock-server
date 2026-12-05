// Presentational scorecard for the AI review (AI 成績單) page: the overall figures and the
// per-group breakdowns. Everything comes from props; no data fetching happens here.
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { ClockIcon } from "@/components/icons";
import type { ReviewGroup, ReviewSummary } from "@/lib/api/ai-review";
import { formatPctValue, formatRate, GROUP_TITLE, groupLabel, type GroupField } from "./format";

/**
 * Tone class for a signed figure. Up is red and down is green (Taiwan convention); the
 * classes already carry the colour, so only the sign matters here.
 */
const toneOf = (value: number | null): string =>
  value === null || value === 0 ? "" : value > 0 ? "text-up" : "text-down";

/** `num` plus the direction tone, for table cells holding a return. */
const numCell = (value: number | null): string => {
  const tone = toneOf(value);
  return tone ? `num ${tone}` : "num";
};

function Stat({
  label,
  value,
  note,
  tone = "",
}: {
  label: string;
  value: string;
  note: string;
  tone?: string;
}) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className={`stat-value ${tone}`.trim()}>{value}</div>
      <div className="stat-note">{note}</div>
    </div>
  );
}

/** Headline figures for the whole review window, or a calm note while nothing is scored. */
export function ScoreSummary({ summary }: { summary: ReviewSummary }) {
  const { overall } = summary;
  return (
    <Card
      title="整體成績"
      sub={`近 ${summary.days} 天・${summary.horizon} 個交易日後`}
      className="air-score-summary"
    >
      {summary.scored === 0 ? (
        <EmptyState icon={<ClockIcon size={22} />} title="還沒有可以評分的建議">
          {`AI 建議從這項功能上線後開始記錄，要等 ${summary.horizon} 個交易日過完才會有第一批成績。目前有 ${summary.pending} 筆等待中。`}
        </EmptyState>
      ) : (
        <div className="stat-grid">
          <Stat
            label="方向命中率"
            value={formatRate(overall.hit_rate)}
            note={`${overall.hits}／${overall.directional} 筆有方向的建議`}
          />
          <Stat
            label="平均報酬"
            value={formatPctValue(overall.avg_return_pct)}
            note={`共 ${overall.count} 筆`}
            tone={toneOf(overall.avg_return_pct)}
          />
          <Stat
            label="相對大盤"
            value={formatPctValue(overall.avg_directional_excess_pct)}
            note="照 AI 方向操作的超額報酬"
            tone={toneOf(overall.avg_directional_excess_pct)}
          />
          <Stat
            label="量化訊號命中率"
            value={formatRate(overall.signal_hit_rate)}
            note={`同一批樣本，${overall.signal_hits}／${overall.signal_directional} 筆`}
          />
          {overall.with_levels > 0 && (
            <Stat
              label="先到目標價"
              value={`${overall.target_first} 筆`}
              note={`先到停損 ${overall.stop_first} 筆，共 ${overall.with_levels} 筆有設價位`}
            />
          )}
        </div>
      )}
      <p className="note air-counts">
        {`已評分 ${summary.scored} 筆，等待中 ${summary.pending} 筆，未列入 ${summary.excluded} 筆（回溯日期、資料不足或遇到除權）。`}
      </p>
    </Card>
  );
}

/** One breakdown table (by kind, prompt version, regime or stance); nothing when empty. */
export function GroupTable({
  field,
  groups,
}: {
  field: GroupField;
  groups: ReviewGroup[];
}) {
  if (groups.length === 0) return null;
  return (
    <Card title={GROUP_TITLE[field]} className="air-group-card">
      <div className="table-wrap">
        <table className="data-table air-group-table">
          <caption className="sr-only">{`${GROUP_TITLE[field]}的命中率與平均報酬`}</caption>
          <thead>
            <tr>
              <th scope="col">分組</th>
              <th scope="col">樣本數</th>
              <th scope="col">命中率</th>
              <th scope="col">平均報酬</th>
              <th scope="col">平均超額</th>
              <th scope="col">量化訊號命中率</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((group) => (
              <tr key={group.key}>
                <th scope="row">{groupLabel(field, group.key)}</th>
                <td className="num">{group.count}</td>
                <td className="num">
                  {formatRate(group.hit_rate)}
                  <span className="muted">{`（${group.hits}／${group.directional}）`}</span>
                </td>
                <td className={numCell(group.avg_return_pct)}>{formatPctValue(group.avg_return_pct)}</td>
                <td className={numCell(group.avg_excess_pct)}>{formatPctValue(group.avg_excess_pct)}</td>
                <td className="num">{formatRate(group.signal_hit_rate)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
