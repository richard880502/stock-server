import type { SourceDay, SourceHealth } from "@/lib/api/data-health";
import { figure, formatMoment, recordedDays, shortDay } from "./format";

/** Sum of a figure over days; null when not one day recorded it. */
function total(days: SourceDay[], field: "requests" | "blocked" | "errors" | "records"): number | null {
  const known = days.map((d) => d[field]).filter((v): v is number => v !== null);
  return known.length === 0 ? null : known.reduce((a, b) => a + b, 0);
}

function lastWeek(source: SourceHealth): SourceDay[] {
  return source.days.slice(-7);
}

function state(source: SourceHealth): string {
  if (source.blocked_now) {
    return source.blocked_until ? `被擋，到 ${formatMoment(source.blocked_until)} 前暫停` : "被擋";
  }
  return "正常";
}

function dayFigure(source: SourceHealth, day: SourceDay): string {
  return source.mode === "requests" ? figure(day.requests) : figure(day.records);
}

/** Per external source: requests (or collection records), the cap, blocks and failures. */
export function SourceTable({ sources }: { sources: SourceHealth[] }) {
  return (
    <div className="dh-sources-wrap" role="region" aria-label="外部來源的請求量，可左右捲動" tabIndex={0}>
      <table className="dh-sources">
        <caption className="sr-only">每個外部來源今天與近七天的請求量、上限、被擋與失敗次數</caption>
        <thead>
          <tr>
            <th scope="col">來源</th>
            <th scope="col">今天</th>
            <th scope="col">每日上限</th>
            <th scope="col">近 7 天合計</th>
            <th scope="col">被擋</th>
            <th scope="col">失敗</th>
            <th scope="col">狀態</th>
          </tr>
        </thead>
        <tbody>
          {sources.map((source) => {
            const today = source.days[source.days.length - 1];
            const week = lastWeek(source);
            const unit = source.mode === "requests" ? "次請求" : "筆紀錄";
            return (
              <tr key={source.key} data-blocked={source.blocked_now ? "true" : undefined}>
                <th scope="row" className="dh-source-name">
                  <details>
                    <summary>{source.name}</summary>
                    <SourceDetail source={source} />
                  </details>
                </th>
                <td>
                  {today ? dayFigure(source, today) : "—"}
                  <span className="dh-unit"> {unit}</span>
                </td>
                <td>{source.cap !== null ? figure(source.cap) : "—"}</td>
                <td>{figure(total(week, source.mode === "requests" ? "requests" : "records"))}</td>
                <td>{figure(total(week, "blocked"))}</td>
                <td>{figure(total(week, "errors"))}</td>
                <td data-state={source.blocked_now ? "blocked" : "ok"}>{state(source)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="note dh-sources-note">
        「—」表示這個數字沒有被記錄下來。只有 PTT、新聞來源與 AI 模型有真正的請求次數；
        交易所、期交所、公開資訊觀測站等來源只留下「每次收錄的結果」，所以這裡顯示收錄紀錄筆數，
        看不到被擋與失敗的次數。點來源名稱可展開每天的明細。
      </p>
    </div>
  );
}

function SourceDetail({ source }: { source: SourceHealth }) {
  const days = recordedDays(source);
  return (
    <div className="dh-source-detail">
      {source.cap_note && <p>{source.cap_note}</p>}
      {source.note && <p>{source.note}</p>}
      {days.length === 0 ? (
        <p>這個區間沒有任何紀錄。</p>
      ) : (
        <table className="dh-source-days">
          <thead>
            <tr>
              <th scope="col">日期</th>
              <th scope="col">{source.mode === "requests" ? "請求" : "收錄紀錄"}</th>
              <th scope="col">被擋</th>
              <th scope="col">失敗</th>
            </tr>
          </thead>
          <tbody>
            {[...days].reverse().map((day) => (
              <tr key={day.day}>
                <th scope="row">{shortDay(day.day)}</th>
                <td>{dayFigure(source, day)}</td>
                <td>{figure(day.blocked)}</td>
                <td>{figure(day.errors)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
