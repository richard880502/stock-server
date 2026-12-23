"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import type { Book, PlaybookStatus, RecordQuery, TradeState } from "@/lib/api/playbook";
import { ListTab } from "./list-tab";
import { RecordTab } from "./record-tab";
import { RulesTab } from "./rules-tab";
import "./playbook-page.css";

export type PlaybookTab = "list" | "record" | "rules";
export type ListStatus = Extract<PlaybookStatus, "enter" | "wait" | "avoid">;

/** Everything the page shows is chosen by the query string, so reload and Back keep it. */
export type PageState = {
  tab: PlaybookTab;
  /** 名單: only stocks in this state. */
  status: ListStatus | null;
  /** 成績: filters. */
  rulebook: string | null;
  version: number | null;
  setup: string | null;
  book: Book | null;
  state: TradeState | null;
  /** 成績: 1-based page of the trade list. */
  page: number;
};

export const PAGE_SIZE = 50;

export const TAB_LABEL: Record<PlaybookTab, string> = { list: "名單", record: "成績", rules: "規則" };
export const BOOK_LABEL: Record<Book, string> = {
  live: "正式紀錄",
  blocked: "大盤叫你等的（模擬）",
  shadow: "試跑中的規則",
};
export const TRADE_STATE_LABEL: Record<TradeState, string> = {
  pending: "等成交",
  open: "持有中",
  closed: "已結束",
  unfilled: "未成交",
  void: "作廢",
};

const TABS = Object.keys(TAB_LABEL) as PlaybookTab[];
const LIST_STATUSES: ListStatus[] = ["enter", "wait", "avoid"];

const oneOf = <T extends string>(value: string | null, allowed: readonly T[]): T | null =>
  allowed.find((item) => item === value) ?? null;

const positive = (value: string | null): number | null => {
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : null;
};

/** Unknown or malformed values fall back to "no filter". */
export function parsePageState(search: URLSearchParams | null): PageState {
  const get = (name: string) => search?.get(name) || null;
  return {
    tab: oneOf(get("tab"), TABS) ?? "list",
    status: oneOf(get("status"), LIST_STATUSES),
    rulebook: get("rulebook"),
    version: positive(get("version")),
    setup: get("setup"),
    book: oneOf(get("book"), Object.keys(BOOK_LABEL) as Book[]),
    state: oneOf(get("state"), Object.keys(TRADE_STATE_LABEL) as TradeState[]),
    page: positive(get("page")) ?? 1,
  };
}

/** Only what differs from the defaults, and only what the tab uses. */
export function playbookHref(state: Partial<PageState> & { tab: PlaybookTab }): string {
  const query = new URLSearchParams({ tab: state.tab });
  const names =
    state.tab === "list"
      ? (["status"] as const)
      : state.tab === "record"
        ? (["rulebook", "version", "setup", "book", "state", "page"] as const)
        : [];
  for (const name of names) {
    const value = state[name];
    if (value && !(name === "page" && value === 1)) query.set(name, String(value));
  }
  return `/playbook?${query}`;
}

export function recordQuery(state: PageState): RecordQuery {
  return {
    rulebook: state.rulebook ?? undefined,
    version: state.version ?? undefined,
    setup: state.setup ?? undefined,
    book: state.book ?? undefined,
    state: state.state ?? undefined,
    limit: PAGE_SIZE,
    offset: (state.page - 1) * PAGE_SIZE,
  };
}

/** The loading and failure states of a tab; `children` draws the answer. */
export function Resource<T>({
  data,
  error,
  reload,
  children,
}: {
  data: T | null;
  error: { message: string } | null;
  reload: () => void;
  children: (data: T) => ReactNode;
}) {
  if (data) return children(data);
  if (!error) {
    return (
      <div className="card" aria-busy="true">
        <span className="skeleton line" style={{ width: "55%" }} />
        <span className="skeleton line" style={{ width: "85%" }} />
      </div>
    );
  }
  return (
    <div className="card">
      <p className="note" role="status">
        {error.message}
      </p>
      <div className="pb-actions">
        <button type="button" className="button small" onClick={reload}>
          重試
        </button>
      </div>
    </div>
  );
}

export function PlaybookPage() {
  const search = useSearchParams();
  const router = useRouter();
  const state = parsePageState(search);
  // push, not replace: Back steps through the filters that were chosen.
  const go = (next: PageState) => router.push(playbookHref(next), { scroll: false });

  return (
    <section className="pbp-page">
      <div className="view-heading">
        <h1>進出場</h1>
        <p>規則的做法、目前的名單，以及每一筆紀錄的結果。</p>
      </div>
      <nav className="lab-switch pbp-tabs" aria-label="進出場頁籤">
        {TABS.map((tab) => (
          <Link
            key={tab}
            href={playbookHref({ tab })}
            scroll={false}
            className="lab-switch-link"
            aria-current={tab === state.tab ? "page" : undefined}
          >
            {TAB_LABEL[tab]}
          </Link>
        ))}
      </nav>
      {state.tab === "list" && <ListTab state={state} />}
      {state.tab === "record" && <RecordTab state={state} onChange={go} />}
      {state.tab === "rules" && <RulesTab />}
    </section>
  );
}
