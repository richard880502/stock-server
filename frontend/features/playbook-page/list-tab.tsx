"use client";

import Link from "next/link";
import { Direction } from "@/components/direction";
import { listTitle } from "@/features/playbook-today/list-changes";
import { OddsLine } from "@/features/playbook/odds-line";
import { StatusTag } from "@/features/playbook/status-tag";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import {
  getPlaybookToday,
  PLAYBOOK_STATUS_LABEL,
  type PlaybookStatus,
  type PlaybookToday,
  type TodayEntry,
  type TodayList,
} from "@/lib/api/playbook";
import { formatPrice, formatSigned, shortDate } from "@/lib/format";
import { stockHref } from "@/lib/stock-routes";
import { type ListStatus, type PageState, playbookHref, Resource } from "./playbook-page";

const loadToday = (_key: string, signal: AbortSignal) => getPlaybookToday({ signal });

const FILTERS: (ListStatus | null)[] = [null, "enter", "wait", "avoid"];
const ORDER: PlaybookStatus[] = ["enter", "wait", "avoid", "insufficient", "not_listed"];

/** Stocks on both lists first, then by rank. */
const byListOrder = (a: TodayEntry, b: TodayEntry) =>
  Number(b.on_both_lists) - Number(a.on_both_lists) || a.rank - b.rank;

function Entry({ entry }: { entry: TodayEntry }) {
  return (
    <li className="pbp-entry">
      <div className="pb-item-head">
        <StatusTag status={entry.status} />
        <Link href={stockHref(entry.symbol)} className="pbp-symbol">
          {entry.name} <span className="num">{entry.symbol}</span>
        </Link>
        {entry.close !== null && <span className="num">{formatPrice(entry.close)} 元</span>}
        {entry.change_pct !== null && (
          <Direction value={entry.change_pct}>{formatSigned(entry.change_pct)}%</Direction>
        )}
      </div>
      <p className="note">
        名單日第 {entry.rank} 名
        {entry.rank_now !== null && `（最新第 ${entry.rank_now} 名）`}
        {entry.listed_text && `｜${entry.listed_text}`}
        {entry.on_both_lists && "｜兩份名單都上榜"}
      </p>
      <p className="pbp-reason">{entry.reason_text}</p>
    </li>
  );
}

function SetupList({
  list,
  status,
  statsChecked,
  dropped,
}: {
  list: TodayList;
  status: ListStatus | null;
  statsChecked: boolean;
  dropped: PlaybookToday["dropped"];
}) {
  const entries = list.entries.filter((entry) => !status || entry.status === status).sort(byListOrder);
  const gone = dropped.filter((item) => item.setup === list.setup);
  return (
    <section className="card pbp-card" aria-label={list.label}>
      <h2 className="card-title">{list.label}</h2>
      <OddsLine odds={list.odds} state={list.odds_state} statsChecked={statsChecked} variant="short" />
      {ORDER.map((group) => {
        const inGroup = entries.filter((entry) => entry.status === group);
        if (!inGroup.length) return null;
        return (
          <section key={group} className="pb-section" aria-label={PLAYBOOK_STATUS_LABEL[group]}>
            <h3>
              {PLAYBOOK_STATUS_LABEL[group]}（{inGroup.length} 檔）
            </h3>
            <ul className="pb-list">
              {inGroup.map((entry) => (
                <Entry key={entry.symbol} entry={entry} />
              ))}
            </ul>
          </section>
        );
      })}
      {!entries.length && (
        <p className="note">{list.note ?? (status ? "這個狀態目前沒有股票。" : "目前的名單沒有股票。")}</p>
      )}
      {gone.length > 0 && (
        <p className="note">
          掉出名單：
          {gone.map((item, index) => (
            <span key={item.symbol}>
              {index > 0 && "、"}
              <Link href={stockHref(item.symbol)}>
                {item.name} {item.symbol}
              </Link>
            </span>
          ))}
        </p>
      )}
    </section>
  );
}

export function ListView({ data, state }: { data: PlaybookToday; state: PageState }) {
  const { market, rulebook } = data;
  return (
    <>
      <section className="card pbp-card" aria-label="大盤">
        {market && (
          <>
            <p className="pbp-market">{market.state_text}</p>
            <p>{market.change_text}</p>
            <p className="note">{market.summary_text}</p>
            <h2 className="card-title">
              {listTitle(
                market.exposure,
                data.lists.some((list) => list.entries.some((entry) => entry.status === "enter")),
              )}
            </h2>
          </>
        )}
        <p className="note">
          {[
            data.as_of && `依 ${shortDate(data.as_of)} 收盤`,
            data.review_date && `名單依 ${shortDate(data.review_date)} 收盤`,
            rulebook && rulebook.label,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {data.refresh_text && <p className="note">{data.refresh_text}</p>}
        {data.data_note && <p className="note">{data.data_note}</p>}
      </section>

      {data.lists.length > 0 && (
        <nav className="lab-switch" aria-label="名單狀態篩選">
          {FILTERS.map((status) => (
            <Link
              key={status ?? "all"}
              href={playbookHref({ tab: "list", status })}
              scroll={false}
              className="lab-switch-link"
              aria-current={status === state.status ? "page" : undefined}
            >
              {status ? PLAYBOOK_STATUS_LABEL[status] : "全部"}
            </Link>
          ))}
        </nav>
      )}

      {data.lists.map((list) => (
        <SetupList
          key={list.setup}
          list={list}
          status={state.status}
          statsChecked={rulebook?.stats_checked ?? false}
          dropped={data.dropped}
        />
      ))}
      <p className="note">{data.disclaimer}</p>
    </>
  );
}

export function ListTab({ state }: { state: PageState }) {
  const { data, error, reload } = usePlaybookResource("today", loadToday);
  return (
    <Resource data={data} error={error} reload={reload}>
      {(today) => <ListView data={today} state={state} />}
    </Resource>
  );
}
