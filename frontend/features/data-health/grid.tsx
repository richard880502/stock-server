import type { CellStatus, DatasetHealth } from "@/lib/api/data-health";
import {
  ageText,
  cellLabel,
  LEVEL_LABEL,
  shortDay,
  STATUS_LABEL,
  STATUS_MARK,
  STATUS_ORDER,
  weekday,
} from "./format";

/** What each colour and mark means; the grid never relies on colour alone. */
export function Legend() {
  return (
    <ul className="dh-legend" aria-label="圖例">
      {STATUS_ORDER.map((status) => (
        <li key={status}>
          <span className="dh-cell dh-legend-cell" data-status={status} aria-hidden="true">
            {STATUS_MARK[status]}
          </span>
          {STATUS_LABEL[status]}
        </li>
      ))}
    </ul>
  );
}

function Cell({ name, day, status, count }: { name: string; day: string; status: CellStatus; count: number }) {
  const label = cellLabel(name, day, status, count);
  return (
    <td className="dh-cell" data-status={status} title={label}>
      <span aria-hidden="true">{STATUS_MARK[status]}</span>
      <span className="sr-only">{label}</span>
    </td>
  );
}

function DatasetRow({ dataset, days }: { dataset: DatasetHealth; days: string[] }) {
  const byDay = new Map(dataset.days.map((cell) => [cell.day, cell]));
  return (
    <tr data-level={dataset.level}>
      <th scope="row" className="dh-name" title={dataset.note ?? undefined}>
        <span className="dh-name-main">{dataset.name}</span>
        <span className="dh-name-sub">
          <span className="dh-level" data-level={dataset.level}>
            {LEVEL_LABEL[dataset.level]}
          </span>
          {dataset.disabled
            ? "已停用"
            : ageText(dataset.age_sessions, dataset.latest_date, dataset.lag_unit)}
        </span>
      </th>
      {days.map((day) => {
        const cell = byDay.get(day);
        return (
          <Cell
            key={day}
            name={dataset.name}
            day={day}
            status={cell?.status ?? "not_expected"}
            count={cell?.count ?? 0}
          />
        );
      })}
    </tr>
  );
}

/**
 * Datasets as rows, days as columns. Wide on purpose: the wrapper scrolls sideways on a phone
 * while the dataset names stay in view.
 */
export function HealthGrid({ datasets, days }: { datasets: DatasetHealth[]; days: string[] }) {
  const groups: { name: string; items: DatasetHealth[] }[] = [];
  for (const dataset of datasets) {
    const last = groups[groups.length - 1];
    if (last && last.name === dataset.group) last.items.push(dataset);
    else groups.push({ name: dataset.group, items: [dataset] });
  }
  return (
    <div className="dh-grid-wrap" role="region" aria-label="資料集每日收錄狀態，可左右捲動" tabIndex={0}>
      <table className="dh-grid">
        <caption className="sr-only">
          每一列是一種資料，每一欄是一天；✓ 已收齊、△ 只收到一部分、✕ 沒收到、… 今天稍晚才會有、· 不需要、− 已停用。
        </caption>
        <thead>
          <tr>
            <th scope="col" className="dh-name">
              資料集
            </th>
            {days.map((day) => (
              <th
                key={day}
                scope="col"
                className="dh-day"
                data-weekend={["六", "日"].includes(weekday(day)) ? "true" : undefined}
              >
                <span>{shortDay(day)}</span>
                <span className="dh-day-week">{weekday(day)}</span>
              </th>
            ))}
          </tr>
        </thead>
        {groups.map((group) => (
          <tbody key={group.name}>
            <tr className="dh-group">
              <th scope="colgroup" colSpan={days.length + 1}>
                {group.name}
              </th>
            </tr>
            {group.items.map((dataset) => (
              <DatasetRow key={dataset.key} dataset={dataset} days={days} />
            ))}
          </tbody>
        ))}
      </table>
    </div>
  );
}
