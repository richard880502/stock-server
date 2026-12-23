// Presentational scorecard for the AI review (AI 成績單) page: the overall figures and the
// per-group breakdowns. Everything comes from props; no data fetching happens here.
import Link from "next/link";
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { ClockIcon } from "@/components/icons";
import { VIEWS } from "@/components/view-tabs";
import type { ReviewGroup, ReviewSummary } from "@/lib/api/ai-review";
import { formatPctValue, formatRate, GROUP_TITLE, groupLabel, type GroupField } from "./format";

/**
 * Tone class for a signed figure. Up is red and down is green (Taiwan convention); the
 * classes already carry the colour, so only the sign matters here.
 */
const toneOf = (value: number | null): string =>
  value === null || value === 0 ? "" : value > 0 ? "text-up" : "text-down";

/** The entry/exit page, whose 成績 tab holds the track record of the fixed rules. */
const RECORD_PAGE = "/playbook";

/**
 * What these figures cover. Once the entry/exit page is in the navigation it also says that the
 * record there is a separate one.
 */
export function ScopeNote({ views = VIEWS }: { views?: readonly { href: string }[] }) {
  const hasRecordPage = views.some((view) => view.href === RECORD_PAGE);
  return (
    <p className="note">
      這裡是 AI 判讀、多空辯論與交易提案的成績，以建議當天的收盤價為進場價。
      {hasRecordPage && (
        <>
          和「進出場」頁依固定規則給的建議是兩套成績，不能直接比較。
          <Link href={`${RECORD_PAGE}?tab=record`}>查看進出場建議的成績</Link>
        </>
      )}
    </p>
  );
}

/** A table cell holding an average return, or only the sample count when there is none. */
function ReturnCell({ value, count }: { value: number | null; count: number }) {
  if (value === null) return <td className="num muted">{`${count} 筆`}</td>;
  return <td className={`num ${toneOf(value)}`.trim()}>{formatPctValue(value)}</td>;
}

/** An average-return stat; only the sample count when the sample is too small. */
function ReturnStat({
  label,
  value,
  count,
  note,
}: {
  label: string;
  value: number | null;
  count: number;
  note: string;
}) {
  return (
    <Stat
      label={label}
      value={value === null ? `${count} 筆` : formatPctValue(value)}
      note={value === null ? `${note}・樣本不足` : `${note}・共 ${count} 筆`}
      tone={toneOf(value)}
    />
  );
}

/** A hit-rate stat; `hits／total 筆` when the sample is too small for a percentage. */
function RateStat({
  label,
  rate,
  hits,
  total,
  note,
}: {
  label: string;
  rate: number | null;
  hits: number;
  total: number;
  note: string;
}) {
  return (
    <Stat
      label={label}
      value={rate === null ? `${hits}／${total} 筆` : formatRate(rate)}
      note={rate === null ? `${note}・樣本不足` : `${note}・${hits}／${total} 筆`}
    />
  );
}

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
          <RateStat
            label="方向命中率"
            rate={overall.hit_rate}
            hits={overall.hits}
            total={overall.directional}
            note="有方向的建議"
          />
          <ReturnStat
            label="偏多建議後平均報酬"
            value={overall.bullish_avg_return_pct}
            count={overall.bullish}
            note="偏多"
          />
          <ReturnStat
            label="偏空建議後股價平均"
            value={overall.bearish_avg_return_pct}
            count={overall.bearish}
            note="偏空或謹慎，正值代表股價上漲"
          />
          <ReturnStat
            label="相對大盤"
            value={overall.avg_directional_excess_pct}
            count={overall.directional_excess_count}
            note="照 AI 方向操作的超額報酬"
          />
          <RateStat
            label="同批 AI 命中率"
            rate={overall.paired_hit_rate}
            hits={overall.paired_hits}
            total={overall.paired}
            note="AI 與量化都有方向"
          />
          <RateStat
            label="同批技術訊號命中率"
            rate={overall.signal_hit_rate}
            hits={overall.signal_hits}
            total={overall.paired}
            note="AI 與量化都有方向"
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
        {`已評分 ${summary.scored} 筆，等待中 ${summary.pending} 筆，未列入 ${summary.excluded} 筆（回溯日期、資料不足或遇到除權）。有方向的樣本少於 ${summary.min_samples} 筆時只寫筆數，不顯示百分比。`}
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
          <caption className="sr-only">{`${GROUP_TITLE[field]}的命中率，以及偏多、偏空分開的平均報酬`}</caption>
          <thead>
            <tr>
              <th scope="col">分組</th>
              <th scope="col">樣本數</th>
              <th scope="col">命中率</th>
              <th scope="col">偏多平均報酬</th>
              <th scope="col">偏空後股價平均</th>
              <th scope="col">照方向超額</th>
              <th scope="col">同批命中率（AI／量化）</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((group) => (
              <tr key={group.key}>
                <th scope="row">{groupLabel(field, group.key)}</th>
                <td className="num">{group.count}</td>
                <td className="num">
                  {group.hit_rate === null ? (
                    <span className="muted">{`${group.hits}／${group.directional} 筆`}</span>
                  ) : (
                    <>
                      {formatRate(group.hit_rate)}
                      <span className="muted">{`（${group.hits}／${group.directional}）`}</span>
                    </>
                  )}
                </td>
                <ReturnCell value={group.bullish_avg_return_pct} count={group.bullish} />
                <ReturnCell value={group.bearish_avg_return_pct} count={group.bearish} />
                <ReturnCell value={group.avg_directional_excess_pct} count={group.directional_excess_count} />
                <td className="num">
                  {group.paired_hit_rate === null ? (
                    <span className="muted">{`${group.paired_hits}／${group.signal_hits}，共 ${group.paired} 筆`}</span>
                  ) : (
                    <>
                      {`${formatRate(group.paired_hit_rate)}／${formatRate(group.signal_hit_rate)}`}
                      <span className="muted">{`（${group.paired} 筆）`}</span>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
