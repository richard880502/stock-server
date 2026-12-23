"use client";

import Link from "next/link";
import { Direction } from "@/components/direction";
import { WatchlistStar } from "@/components/watchlist-star";
import { StatusTag } from "@/features/playbook/status-tag";
import type { DroppedEntry, TodayEntry, TodayList } from "@/lib/api/playbook";
import { formatPrice, formatSigned, shortDate } from "@/lib/format";
import { stockHref } from "@/lib/stock-routes";

export const LIST_ROWS = 5;
export const ENTRY_TITLE = "符合進場條件";
// The market is out: the heading must not contain the words used for "you can enter".
export const WATCH_TITLE_MARKET_OUT = "觀察名單（等大盤轉強才動作）";
export const WATCH_TITLE = "觀察名單";

/** What the list may be called: "entry" only when the market allows it and a stock passes. */
export const listTitle = (exposure: number, anyEnter: boolean) =>
  exposure <= 0 ? WATCH_TITLE_MARKET_OUT : anyEnter ? ENTRY_TITLE : WATCH_TITLE;

export type ListRow = TodayEntry & { ranks: { label: string; rank: number }[] };

/** One row per stock: on both lists first, then by best rank. */
export function mergeLists(lists: TodayList[]): ListRow[] {
  const rows = new Map<string, ListRow>();
  for (const list of lists) {
    for (const entry of list.entries) {
      const rank = { label: list.label, rank: entry.rank };
      const row = rows.get(entry.symbol);
      if (!row) {
        rows.set(entry.symbol, { ...entry, ranks: [rank] });
        continue;
      }
      // "enter" on either list wins; new only if it is new everywhere.
      const chosen = entry.status === "enter" ? entry : row;
      rows.set(entry.symbol, {
        ...row,
        status: chosen.status,
        reason_text: chosen.reason_text,
        rank: Math.min(row.rank, entry.rank),
        is_new: row.is_new && entry.is_new,
        weeks_on_list: Math.max(row.weeks_on_list, entry.weeks_on_list),
        listed_text: entry.weeks_on_list > row.weeks_on_list ? entry.listed_text : row.listed_text,
        on_both_lists: true,
        ranks: [...row.ranks, rank],
      });
    }
  }
  return [...rows.values()].sort((a, b) => Number(b.on_both_lists) - Number(a.on_both_lists) || a.rank - b.rank);
}

function Row({ row, marketOut }: { row: ListRow; marketOut: boolean }) {
  // While the market is out nothing is shown as enterable, whatever the row says.
  const status = marketOut && row.status === "enter" ? "wait" : row.status;
  const showReason = marketOut ? status === "avoid" || status === "insufficient" : status !== "enter";
  return (
    <li className="ta-stock">
      <div className="ta-stock-head">
        <WatchlistStar symbol={row.symbol} variant="icon" />
        <Link href={stockHref(row.symbol)} className="ta-name">
          {row.name} <span className="mono">{row.symbol.replace(/\.TWO?$/, "")}</span>
        </Link>
        {status !== "wait" && status !== "enter" && <StatusTag status={status} />}
        {row.close !== null && (
          <span className="ta-price num">
            {formatPrice(row.close)}{" "}
            {row.change_pct !== null && (
              <Direction value={row.change_pct}>{formatSigned(row.change_pct, 2)}%</Direction>
            )}
          </span>
        )}
      </div>
      <p className="note">
        {row.ranks.map((item) => `${item.label} 第 ${item.rank} 名`).join("、")}
        {row.listed_text && `｜${row.listed_text}`}
        {showReason && row.reason_text && `｜${row.reason_text}`}
      </p>
    </li>
  );
}

/** Block 3: the current list, or only the enterable stocks on a day that has any. */
export function ListChanges({
  lists,
  dropped,
  exposure,
  reviewDate,
  refreshText,
}: {
  lists: TodayList[];
  dropped: DroppedEntry[];
  /** Share the market rule holds; 0 = out. */
  exposure: number;
  reviewDate: string | null;
  /** When the lists change, from the backend. */
  refreshText: string;
}) {
  const marketOut = exposure <= 0;
  const all = mergeLists(lists);
  const enterable = marketOut ? [] : all.filter((row) => row.status === "enter");
  const rows = enterable.length > 0 ? enterable : all;
  const title = listTitle(exposure, enterable.length > 0);
  const more = rows.length - LIST_ROWS;
  const unavailable = lists.filter((list) => list.note);
  return (
    <section className="ta-block" aria-label="名單">
      <h3>{title}</h3>
      {rows.length === 0 ? (
        unavailable.length === 0 && <p className="note">目前的名單沒有股票。</p>
      ) : (
        <ul className="ta-rows">
          {rows.slice(0, LIST_ROWS).map((row) => (
            <Row key={row.symbol} row={row} marketOut={marketOut} />
          ))}
        </ul>
      )}
      {unavailable.map((list) => (
        <p key={list.setup} className="note">
          {list.label}：{list.note}
        </p>
      ))}
      {dropped.length > 0 && (
        <p className="note">
          掉出名單：{[...new Set(dropped.map((item) => `${item.name} ${item.symbol.replace(/\.TWO?$/, "")}`))].join("、")}
        </p>
      )}
      {reviewDate && (
        <p className="note">
          {refreshText}目前名單依 {shortDate(reviewDate)} 收盤
        </p>
      )}
      <Link href="/playbook" className="today-more">
        {more > 0 ? `另有 ${more} 檔，到進出場看全部 →` : "到進出場看全部 →"}
      </Link>
    </section>
  );
}
