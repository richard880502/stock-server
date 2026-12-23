"use client";

import { useMemo, useState } from "react";
import { JobStatusChip } from "@/components/status-chip";
import { HoldingForm } from "@/features/playbook/holding-form";
import { HoldingTag, StatusTag } from "@/features/playbook/status-tag";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import {
  deletePlaybookHolding,
  getPlaybookToday,
  type HoldingItem,
  type HoldingsResponse,
  HOLDING_STATE_LABEL,
  listPlaybookHoldings,
  type PlaybookStatus,
  type PlaybookToday,
  type TodayEntry,
} from "@/lib/api/playbook";
import type { WatchlistItem } from "@/lib/api/types";
import { shortDate } from "@/lib/format";
import { isEtfSymbol } from "@/lib/symbols";
import "./playbook-cell.css";

/** What today's lists and the holdings say about one stock. */
export type StockPlaybook = {
  holding: HoldingItem | null;
  listed: { setup: string; label: string; entry: TodayEntry }[];
};

type Resource<T> = { data: T | null; error: { message: string } | null; reload: () => void };

export type WatchlistPlaybook = {
  today: Resource<PlaybookToday | null>;
  holdings: Resource<HoldingsResponse | null>;
  /** By upper-case symbol; stocks neither listed nor held are absent. */
  stocks: ReadonlyMap<string, StockPlaybook>;
};

export function playbookByStock(today: PlaybookToday | null, holdings: HoldingsResponse | null) {
  const stocks = new Map<string, StockPlaybook>();
  const of = (symbol: string) => {
    const key = symbol.toUpperCase();
    let stock = stocks.get(key);
    if (!stock) stocks.set(key, (stock = { holding: null, listed: [] }));
    return stock;
  };
  for (const list of today?.lists ?? []) {
    for (const entry of list.entries) of(entry.symbol).listed.push({ setup: list.setup, label: list.label, entry });
  }
  for (const item of holdings?.items ?? []) of(item.symbol).holding = item;
  return stocks;
}

// An empty key means there is no list yet: ask for nothing.
const loadToday = (key: string, signal: AbortSignal) =>
  key ? getPlaybookToday({ signal }) : Promise.resolve(null);
const loadHoldings = (key: string, signal: AbortSignal) =>
  key ? listPlaybookHoldings({ signal }) : Promise.resolve(null);

/** One request for the lists and one for the holdings, however many stocks are watched. */
export function useWatchlistPlaybook(userId: string): WatchlistPlaybook {
  const today = usePlaybookResource(userId, loadToday);
  const holdings = usePlaybookResource(userId, loadHoldings);
  const stocks = useMemo(() => playbookByStock(today.data, holdings.data), [today.data, holdings.data]);
  return { today, holdings, stocks };
}

/** A stock on both lists shows the more actionable of its two statuses. */
const STATUS_ORDER: PlaybookStatus[] = ["enter", "wait", "avoid", "insufficient", "not_listed"];

function ListState({ info, playbook }: { info: StockPlaybook | undefined; playbook: WatchlistPlaybook }) {
  const { data, error } = playbook.today;
  const held = Boolean(info?.holding);
  if (!data) return <small>{error ? "名單暫時無法取得" : "名單讀取中…"}</small>;
  if (data.as_of === null) return <small>{data.data_note ?? "名單尚未產生"}</small>;
  if (!info?.listed.length) return held ? null : <StatusTag status="not_listed" />;
  const status = STATUS_ORDER.find((value) => info.listed.some((row) => row.entry.status === value));
  return (
    <>
      {/* A holder reads hold / watch / exit; an entry status beside it would mislead. */}
      {!held && status && <StatusTag status={status} />}
      <small className="num">{info.listed.map((row) => `${row.label} 第 ${row.entry.rank} 名`).join("・")}</small>
    </>
  );
}

function SoldButton({ symbol, name, onSold }: { symbol: string; name: string; onSold: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sell = async () => {
    setBusy(true);
    setError(null);
    try {
      await deletePlaybookHolding(symbol);
      onSold();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "儲存失敗，請再試一次");
      setBusy(false);
    }
  };
  return (
    <>
      <button type="button" className="button small" disabled={busy} aria-label={`${name} 已賣出`} onClick={sell}>
        已賣出
      </button>
      {error && <small className="inline-error" role="alert">{error}</small>}
    </>
  );
}

export function PlaybookCell({
  item,
  info,
  playbook,
}: {
  item: WatchlistItem;
  info: StockPlaybook | undefined;
  playbook: WatchlistPlaybook;
}) {
  const [marking, setMarking] = useState(false);
  const name = item.name || item.symbol;
  const held = info?.holding ?? null;
  const verdict = held?.holding ?? null;
  const { reload } = playbook.holdings;

  return (
    // Shares `col-status` with the table's column styles.
    <td className="col-status col-playbook" data-label="進出場">
      <div className="watch-playbook">
        {item.full_analysis !== "ready" && <JobStatusChip status="running">分析準備中</JobStatusChip>}
        {held && (verdict ? (
          <>
            <HoldingTag status={verdict.status} />
            {verdict.headline !== HOLDING_STATE_LABEL[verdict.status] && <small>{verdict.headline}</small>}
          </>
        ) : (
          <small>已標記持有，狀態尚未算出</small>
        ))}
        <ListState info={info} playbook={playbook} />
        {held ? (
          <SoldButton symbol={held.symbol} name={name} onSold={reload} />
        ) : playbook.holdings.data && !isEtfSymbol(item.symbol) ? (
          // Offered only once the holdings are known, so a stored one is never overwritten blind;
          // not for an ETF, which has no exit conditions to follow.
          <>
            <button
              type="button"
              className="button small"
              aria-expanded={marking}
              aria-label={`標記持有 ${name}`}
              onClick={() => setMarking(!marking)}
            >
              標記持有
            </button>
            {marking && (
              <HoldingForm
                symbol={item.symbol}
                holding={null}
                onChanged={() => {
                  setMarking(false);
                  reload();
                }}
              />
            )}
          </>
        ) : null}
      </div>
    </td>
  );
}

/** The dates, notes and disclaimer of the column, once for the whole table. */
export function PlaybookFootnote({ playbook }: { playbook: WatchlistPlaybook }) {
  const { today, holdings } = playbook;
  const dates = today.data?.as_of
    ? `進出場依 ${shortDate(today.data.as_of)} 收盤` +
      (today.data.review_date ? `，名單依 ${shortDate(today.data.review_date)}` : "")
    : null;
  const disclaimer = today.data?.disclaimer ?? holdings.data?.disclaimer;
  const failures = [
    { label: "進出場名單", resource: today },
    { label: "持有標記", resource: holdings },
  ];
  return (
    <>
      {dates && <p className="num">{dates}{today.data?.data_note ? `。${today.data.data_note}` : ""}</p>}
      {failures.map(({ label, resource }) => resource.error && (
        <p key={label} className="inline-error" role="alert">
          {label}無法取得：{resource.error.message}{" "}
          <button type="button" className="button small" onClick={resource.reload}>
            重試
          </button>
        </p>
      ))}
      {disclaimer && <p>{disclaimer}</p>}
    </>
  );
}
