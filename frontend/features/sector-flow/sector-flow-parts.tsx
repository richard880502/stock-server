import Link from "next/link";
import { Direction } from "@/components/direction";
import { EmptyState } from "@/components/empty-state";
import { InfoIcon } from "@/components/icons";
import type {
  SectorFlowDetail,
  SectorFlowGroup,
  SectorFlowOverview,
  SectorFlowStock,
} from "@/lib/api/sector-flow";
import { directionOf, formatSigned, formatSignedYi, formatSignedPct } from "@/lib/format";
import { stockHref } from "@/lib/stock-routes";
import {
  type FlowMetric,
  cellBackground,
  cellLabel,
  cellText,
  cellTone,
  classificationNote,
  colourScale,
  colourValue,
  concentrationText,
  excludedText,
  holderDominanceText,
  holderNote,
  holderText,
  ruleLines,
  SIGNALS,
  streakLabel,
  weekLabel,
  yiDigits,
  weekTitle,
} from "./sector-flow-model";

const toneClass = (value: number) =>
  directionOf(value) === "up" ? "text-up" : directionOf(value) === "down" ? "text-down" : "";

function SignalChip({ group }: { group: SectorFlowGroup }) {
  if (!group.signal || group.concentrated) return null;
  const signal = SIGNALS[group.signal];
  return (
    <span className={`flow-chip flow-${group.signal}`} title={signal.hint}>
      {signal.label}
    </span>
  );
}

/** Colour key: green to red around zero, with the value the deepest colour stands for. */
export function FlowLegend({ metric, scale }: { metric: FlowMetric; scale: number }) {
  const unit = metric === "turnover_share" ? "個百分點" : "%";
  const [low, high] =
    metric === "net_share"
      ? ["賣超", "買超"]
      : metric === "turnover_share"
        ? ["比重下降", "比重上升"]
        : ["下跌", "上漲"];
  const note =
    metric === "turnover_share"
      ? "格內數字是成交比重，顏色看與前一週相比的增減"
      : metric === "net_share"
        ? "格內數字是法人買賣超占該族群成交金額的比例"
        : "格內數字是族群內個股的平均漲跌";
  return (
    <div className="flow-legend" aria-label="顏色說明">
      <span className="flow-legend-end text-down">{low}</span>
      <span className="flow-legend-bar" aria-hidden="true" />
      <span className="flow-legend-end text-up">{high}</span>
      <small>
        最深的顏色約 ±{scale.toFixed(1)}
        {unit}；{note}
      </small>
    </div>
  );
}

export function FlowGrid({
  data,
  metric,
  selected,
  onSelect,
}: {
  data: SectorFlowOverview;
  metric: FlowMetric;
  selected: string | null;
  onSelect: (code: string) => void;
}) {
  const scale = colourScale(data.groups, metric);
  return (
    <>
      <FlowLegend metric={metric} scale={scale} />
      <p className="scroll-hint">表格可左右滑動，查看更早的週</p>
      <div className="table-wrap flow-grid-wrap" tabIndex={0} role="region" aria-label="族群資金流向熱力圖">
        <table className="flow-grid">
          <caption className="sr-only">
            各產業族群最近 {data.weeks.length} 週的資金流向，由上到下依持續流入的程度排序，點選族群查看個股與逐週明細
          </caption>
          <thead>
            <tr>
              <th scope="col" className="flow-name-col">
                族群
              </th>
              {data.weeks.map((week) => (
                <th
                  key={week.week_start}
                  scope="col"
                  className={`flow-week${week.partial ? " is-partial" : ""}${week.short ? " is-short" : ""}`}
                  title={weekTitle(week)}
                >
                  <span className="num">{weekLabel(week)}</span>
                  {week.partial ? <small>未完整</small> : week.short && <small>短週</small>}
                </th>
              ))}
              <th scope="col" className="flow-total-col">
                累計買賣超
              </th>
              <th scope="col" className="flow-total-col">
                大戶持股變化
              </th>
            </tr>
          </thead>
          <tbody>
            {data.groups.map((group) => (
              <tr key={group.code} className={group.code === selected ? "is-selected" : undefined}>
                <th scope="row" className="flow-name-col">
                  <button
                    type="button"
                    className="flow-name"
                    aria-pressed={group.code === selected}
                    aria-label={`${group.name}，${group.stock_count} 檔，查看逐週明細`}
                    onClick={() => onSelect(group.code)}
                  >
                    <span>{group.name}</span>
                    <small>
                      {group.stock_count} 檔
                      {group.score !== null ? ` · ${streakLabel(group.streak)}` : " · 資料週數不足"}
                    </small>
                    {concentrationText(group) && <small>{concentrationText(group)}</small>}
                    {excludedText(group, data.rules) && <small>{excludedText(group, data.rules)}</small>}
                  </button>
                  <SignalChip group={group} />
                </th>
                {group.cells.map((cell, index) => {
                  const week = data.weeks[index];
                  const tone = cellTone(colourValue(cell, metric), scale);
                  return (
                    <td
                      key={cell.week_start}
                      className={`flow-cell num${week.partial ? " is-partial" : ""}`}
                      style={{ background: cellBackground(tone) }}
                      title={cellLabel(group, cell, week)}
                    >
                      <span aria-hidden="true">{cellText(cell, metric)}</span>
                      <span className="sr-only">{cellLabel(group, cell, week)}</span>
                    </td>
                  );
                })}
                <td className="flow-total-col num">
                  {group.cumulative_net_value === null ? (
                    <span className="muted">未公布</span>
                  ) : (
                    <span className={toneClass(group.cumulative_net_value)}>
                      {formatSignedYi(group.cumulative_net_value, yiDigits(group.cumulative_net_value))} 億
                    </span>
                  )}
                  <small>
                    買 {group.buy_weeks}／賣 {group.sell_weeks} 週
                  </small>
                </td>
                <td className="flow-total-col num">
                  {data.holders.ready && group.large_holder_change_pts !== null ? (
                    <span className={toneClass(group.large_holder_change_pts)}>
                      {holderText(group, data.holders)}
                    </span>
                  ) : (
                    <span className="muted">{holderText(group, data.holders)}</span>
                  )}
                  {holderDominanceText(group) && <small>{holderDominanceText(group)}</small>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="estimate-note">
        <InfoIcon size={14} />
        <span>
          法人買賣超以「買賣股數 × 當日收盤價」估算金額，三大法人合計；漲跌為族群內個股的等權平均。每週以交易日為準（連假週天數較少）。
          {classificationNote(data.classification_date)}
          {holderNote(data.holders)}
        </span>
      </p>
    </>
  );
}

function RankedList({
  title,
  groups,
  empty,
  selected,
  onSelect,
}: {
  title: string;
  groups: SectorFlowGroup[];
  empty: string;
  selected: string | null;
  onSelect: (code: string) => void;
}) {
  return (
    <div className="flow-list">
      <h3>{title}</h3>
      {groups.length === 0 ? (
        <p className="muted">{empty}</p>
      ) : (
        <ol>
          {groups.map((group) => (
            <li key={group.code}>
              <button
                type="button"
                className="flow-list-item"
                aria-pressed={group.code === selected}
                onClick={() => onSelect(group.code)}
              >
                <span className="flow-list-name">{group.name}</span>
                <span className="flow-list-meta">
                  {streakLabel(group.streak)} · 買 {group.buy_weeks}／賣 {group.sell_weeks} 週
                </span>
                {group.cumulative_net_value !== null && (
                  <span className={`num ${toneClass(group.cumulative_net_value)}`}>
                    累計 {formatSignedYi(group.cumulative_net_value, yiDigits(group.cumulative_net_value))} 億
                  </span>
                )}
              </button>
              <SignalChip group={group} />
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function FlowLists({
  data,
  selected,
  onSelect,
}: {
  data: SectorFlowOverview;
  selected: string | null;
  onSelect: (code: string) => void;
}) {
  const byCode = new Map(data.groups.map((group) => [group.code, group]));
  const pick = (codes: string[]) =>
    codes.flatMap((code) => {
      const group = byCode.get(code);
      return group ? [group] : [];
    });
  return (
    <>
      <div className="flow-lists">
        <RankedList
          title="資金持續流入"
          groups={pick(data.inflow_codes)}
          empty="目前沒有族群連續多週被法人買超。"
          selected={selected}
          onSelect={onSelect}
        />
        <RankedList
          title="資金持續流出"
          groups={pick(data.outflow_codes)}
          empty="目前沒有族群連續多週被法人賣超。"
          selected={selected}
          onSelect={onSelect}
        />
      </div>
      <details className="flow-rules">
        <summary>排名怎麼算</summary>
        <ul>
          {ruleLines(data.rules).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </details>
    </>
  );
}

function StockList({ title, stocks }: { title: string; stocks: SectorFlowStock[] }) {
  return (
    <div className="flow-list">
      <h3>{title}</h3>
      {stocks.length === 0 ? (
        <p className="muted">這段期間沒有。</p>
      ) : (
        <ol>
          {stocks.map((stock) => {
            const code = stock.symbol.replace(/\.TWO?$/, "");
            return (
              <li key={stock.symbol}>
                <Link
                  href={stockHref(stock.symbol)}
                  className="flow-list-item"
                  aria-label={`${stock.name || code}（${code}），開啟個股頁`}
                >
                  <span className="flow-list-name">
                    <span className="num">{code}</span> {stock.name}
                  </span>
                  <span className="flow-list-meta num">
                    {stock.window_return_pct === null
                      ? "—"
                      : `期間漲跌 ${formatSigned(stock.window_return_pct, 1)}%`}
                    {stock.net_share_of_turnover !== null &&
                      ` · 占成交 ${formatSignedPct(stock.net_share_of_turnover, 1)}`}
                  </span>
                  <span className={`num ${toneClass(stock.net_value)}`}>
                    {formatSignedYi(stock.net_value)} 億
                  </span>
                </Link>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

export function FlowDetailBody({ detail }: { detail: SectorFlowDetail }) {
  const group = detail.group;
  if (!group) {
    return (
      <EmptyState icon={<InfoIcon size={22} />} title="沒有這個族群的資料">
        這個日期沒有可顯示的逐週明細。
      </EmptyState>
    );
  }
  return (
    <>
      <div className="table-wrap flow-detail-wrap" tabIndex={0} role="region" aria-label={`${group.name}逐週明細`}>
        <table className="flow-detail-table">
          <thead>
            <tr>
              <th scope="col" className="name-col">
                週
              </th>
              <th scope="col" className="num-col">
                外資（億）
              </th>
              <th scope="col" className="num-col">
                投信（億）
              </th>
              <th scope="col" className="num-col">
                自營商（億）
              </th>
              <th scope="col" className="num-col">
                合計（億）
              </th>
              <th scope="col" className="num-col">
                占成交
              </th>
              <th scope="col" className="num-col">
                成交比重
              </th>
              <th scope="col" className="num-col">
                漲跌（等權）
              </th>
              <th scope="col" className="num-col">
                漲跌（成交加權）
              </th>
              <th scope="col" className="num-col">
                檔數
              </th>
            </tr>
          </thead>
          <tbody>
            {group.cells.map((cell, index) => {
              const week = detail.weeks[index];
              const net = (value: number | null) =>
                value === null ? (
                  <span className="muted">未公布</span>
                ) : (
                  <span className={toneClass(value)}>{formatSignedYi(value)}</span>
                );
              return (
                <tr key={cell.week_start} className={week.partial ? "is-partial" : undefined}>
                  <th scope="row" className="name-col" title={weekTitle(week)}>
                    <span className="num">{weekLabel(week)}</span>
                    {week.partial ? <small> 未完整</small> : week.short && <small> 短週</small>}
                  </th>
                  <td className="num-col num">{net(cell.foreign_net_value)}</td>
                  <td className="num-col num">{net(cell.trust_net_value)}</td>
                  <td className="num-col num">{net(cell.dealer_net_value)}</td>
                  <td className="num-col num">{net(cell.total_net_value)}</td>
                  <td className="num-col num">
                    {cell.net_share_of_turnover === null
                      ? "—"
                      : formatSignedPct(cell.net_share_of_turnover, 1)}
                  </td>
                  <td className="num-col num">
                    {(cell.turnover_share * 100).toFixed(2)}%
                    {cell.turnover_share_change !== null ? (
                      <small className={toneClass(cell.turnover_share_change)}>
                        {" "}
                        {formatSigned(cell.turnover_share_change * 100, 2)}
                      </small>
                    ) : (
                      <small className="muted"> —</small>
                    )}
                  </td>
                  <td className="num-col num">
                    {cell.return_equal_pct === null ? "—" : (
                      <Direction value={cell.return_equal_pct} arrow={false}>
                        {formatSigned(cell.return_equal_pct, 1)}%
                      </Direction>
                    )}
                  </td>
                  <td className="num-col num">
                    {cell.return_weighted_pct === null ? "—" : `${formatSigned(cell.return_weighted_pct, 1)}%`}
                  </td>
                  <td className="num-col num">{cell.stock_count || "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="flow-summary">
        {streakLabel(group.streak)}；買超 {group.buy_weeks} 週、賣超 {group.sell_weeks} 週
        {group.share_change !== null &&
          `；成交比重從第一個完整週到最近一個完整週 ${formatSigned(group.share_change * 100, 2)} 個百分點`}
        {group.run_up_pct !== null && `；期間股價 ${formatSigned(group.run_up_pct, 1)}%`}。
        {concentrationText(group) && `${concentrationText(group)}。`}
        {excludedText(group, detail.rules) && `${excludedText(group, detail.rules)}。`} 大戶持股變化：
        {holderText(group, detail.holders)}
        {detail.holders.ready && group.large_holder_change_pts !== null
          ? `（${group.large_holder_stocks} 檔${holderDominanceText(group) ? `，${holderDominanceText(group)}` : ""}）`
          : ""}
        。{classificationNote(detail.classification_date)}
      </p>
      <div className="flow-lists">
        <StockList title="期間法人買超最多" stocks={detail.top_buyers} />
        <StockList title="期間法人賣超最多" stocks={detail.top_sellers} />
      </div>
    </>
  );
}
