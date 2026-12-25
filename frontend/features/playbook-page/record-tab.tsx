"use client";

import Link from "next/link";
import { ResearchTable } from "@/components/research-table";
import { OddsLine } from "@/features/playbook/odds-line";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import {
  getPlaybookRecord,
  type PlaybookTrade,
  type RecordQuery,
  type RecordResponse,
  type RecordSummary,
  type RulebookView,
  type RulesResponse,
} from "@/lib/api/playbook";
import { formatPrice, formatSigned } from "@/lib/format";
import { stockHref } from "@/lib/stock-routes";
import {
  BOOK_LABEL,
  PAGE_SIZE,
  type PageState,
  playbookHref,
  recordQuery,
  Resource,
  TRADE_STATE_LABEL,
} from "./playbook-page";
import { PaperRecord } from "./paper-record";
import { RULEBOOK_STATUS_LABEL, sortRulebooks, useRulebooks } from "./rules-tab";

/** The key carries the whole query, so a changed filter never shows the previous answer. */
const loadRecord = (key: string, signal: AbortSignal) =>
  getPlaybookRecord(JSON.parse(key) as RecordQuery, { signal });

/** Exit kinds of the rulebook, plus a suspended or delisted stock. */
const EXIT_LABEL: Record<string, string> = {
  market_off: "大盤轉弱",
  rank_drop: "掉出名單",
  time_stop: "持有到期",
  take_profit: "停利",
  ma_break: "跌破均線",
  no_quote: "停牌或下市",
};

const HEADERS = ["股票", "版本", "名單", "帳別", "狀態", "名單日", "進場", "出場", "淨報酬", "說明"];

const versionKey = (id: string, version: number) => `${id}@${version}`;

function find(rulebooks: RulebookView[], id: string, version: number) {
  return rulebooks.find((item) => item.id === id && item.version === version);
}

function Summary({ summary, rulebook }: { summary: RecordSummary; rulebook?: RulebookView }) {
  const title = `${summary.setup_label}｜${BOOK_LABEL[summary.book]}`;
  return (
    <section className="pb-section" aria-label={title}>
      <h3>{title}</h3>
      <p className="num">
        已結束 {summary.closed} 筆：{summary.wins} 賺 {summary.losses} 賠
        {!summary.live_odds && "，筆數太少還不算勝率"}
      </p>
      <p className="note num">
        未結束 {summary.open} 筆｜未成交 {summary.unfilled} 筆｜作廢 {summary.void} 筆
      </p>
      {summary.open > 0 && summary.open_avg_pct !== null && (
        <p className="note num">
          未結束 {summary.open} 筆目前平均 {formatSigned(summary.open_avg_pct)}%
        </p>
      )}
      {summary.live_odds && (
        <>
          <h4 className="pbp-subhead">實際成績</h4>
          <OddsLine odds={summary.live_odds} state="ready" statsChecked variant="short" />
        </>
      )}
      {summary.historical_odds && (
        <>
          <h4 className="pbp-subhead">歷史統計（不是上線後的成績）</h4>
          <OddsLine
            odds={summary.historical_odds}
            state="ready"
            statsChecked={rulebook?.stats_checked ?? false}
            variant="short"
          />
        </>
      )}
      {/* Below the threshold the text of a real book only repeats the counts above. */}
      {summary.comparison_text && (summary.book === "blocked" || (summary.live_odds && summary.historical_odds)) && (
        <p>{summary.comparison_text}</p>
      )}
      {summary.warning_text && <p className="pb-unchecked">{summary.warning_text}</p>}
    </section>
  );
}

/** One card per rulebook version: versions (retired ones too) are never added together. */
function Summaries({ summaries, rulebooks }: { summaries: RecordSummary[]; rulebooks: RulebookView[] }) {
  const groups = new Map<string, RecordSummary[]>();
  for (const summary of summaries) {
    const key = versionKey(summary.rulebook_id, summary.version);
    groups.set(key, [...(groups.get(key) ?? []), summary]);
  }
  const rank = (key: string) => {
    const index = rulebooks.findIndex((item) => versionKey(item.id, item.version) === key);
    return index < 0 ? rulebooks.length : index;
  };
  const books = Object.keys(BOOK_LABEL);
  return [...groups]
    .sort(([a], [b]) => rank(a) - rank(b))
    .map(([key, items]) => {
      const { rulebook_id: id, version } = items[0];
      const rulebook = find(rulebooks, id, version);
      const label = rulebook ? rulebook.label : `${id} v${version}`;
      return (
        <section key={key} className="card pbp-card" aria-label={label}>
          <div className="pb-item-head">
            <h2 className="card-title">{label}</h2>
            {rulebook && <span className="pb-tag">{RULEBOOK_STATUS_LABEL[rulebook.status]}</span>}
          </div>
          {[...items]
            .sort((a, b) => books.indexOf(a.book) - books.indexOf(b.book) || a.setup.localeCompare(b.setup))
            .map((summary) => (
              <Summary key={`${summary.setup}|${summary.book}`} summary={summary} rulebook={rulebook} />
            ))}
        </section>
      );
    });
}

function Price({ date, close }: { date: string | null; close: number | null }) {
  if (!date) return "—";
  return (
    <>
      {date}
      {close !== null && `｜${formatPrice(close)}`}
    </>
  );
}

function TradeRow({ trade, rulebook }: { trade: PlaybookTrade; rulebook?: RulebookView }) {
  const setup = rulebook?.setups.find((item) => item.key === trade.setup);
  const reason = [trade.exit_reason && (EXIT_LABEL[trade.exit_reason] ?? trade.exit_reason), trade.note]
    .filter(Boolean)
    .join("：");
  return (
    <tr>
      <td>
        <Link href={stockHref(trade.symbol)}>
          {trade.name} {trade.symbol}
        </Link>
      </td>
      <td>{rulebook ? rulebook.label : `${trade.rulebook_id} v${trade.version}`}</td>
      <td>{setup?.label ?? trade.setup}</td>
      <td>{BOOK_LABEL[trade.book]}</td>
      <td>{TRADE_STATE_LABEL[trade.state]}</td>
      <td>{trade.review_date}</td>
      <td>
        <Price date={trade.entry_date} close={trade.entry_close} />
      </td>
      <td>
        <Price date={trade.exit_date} close={trade.exit_close} />
      </td>
      <td>
        {trade.net_return_pct === null ? "—" : `${formatSigned(trade.net_return_pct)}%`}
        {trade.state === "open" && trade.net_return_pct !== null && <span className="pb-aside">目前</span>}
      </td>
      <td className="pbp-note-cell">{reason || "—"}</td>
    </tr>
  );
}

function Select({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  return (
    <label className="pbp-filter">
      <span className="field-label">{label}</span>
      <select className="input" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">全部</option>
        {options.map(([key, text]) => (
          <option key={key} value={key}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
}

export function RecordFilters({
  state,
  rules,
  onChange,
}: {
  state: PageState;
  rules: RulesResponse | null;
  onChange: (next: PageState) => void;
}) {
  const rulebooks = sortRulebooks(rules?.rulebooks ?? []);
  const set = (patch: Partial<PageState>) => onChange({ ...state, ...patch, page: 1 });
  const version = state.rulebook && state.version ? versionKey(state.rulebook, state.version) : "";
  const setups = new Map(rulebooks.flatMap((item) => item.setups.map((setup) => [setup.key, setup.label])));
  return (
    <div className="pbp-filters">
      <Select
        label="規則版本"
        value={version}
        options={rulebooks.map((item) => [
          versionKey(item.id, item.version),
          `${item.label}（${RULEBOOK_STATUS_LABEL[item.status]}）`,
        ])}
        onChange={(value) => {
          const [id, number] = value.split("@");
          set({ rulebook: id || null, version: number ? Number(number) : null });
        }}
      />
      <Select
        label="名單"
        value={state.setup ?? ""}
        options={[...setups]}
        onChange={(value) => set({ setup: value || null })}
      />
      <Select
        label="帳別"
        value={state.book ?? ""}
        options={Object.entries(BOOK_LABEL)}
        onChange={(value) => set({ book: (value || null) as PageState["book"] })}
      />
      <Select
        label="交易狀態"
        value={state.state ?? ""}
        options={Object.entries(TRADE_STATE_LABEL)}
        onChange={(value) => set({ state: (value || null) as PageState["state"] })}
      />
    </div>
  );
}

export function RecordView({
  data,
  rules,
  state,
}: {
  data: RecordResponse;
  /** Null while loading or unavailable: ids are shown in place of the labels. */
  rules: RulesResponse | null;
  state: PageState;
}) {
  const rulebooks = sortRulebooks(rules?.rulebooks ?? []);
  const summaries = data.summaries.filter(
    (item) =>
      (!state.rulebook || item.rulebook_id === state.rulebook) &&
      (!state.version || item.version === state.version) &&
      (!state.setup || item.setup === state.setup) &&
      (!state.book || item.book === state.book),
  );
  const pages = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
  return (
    <>
      <Summaries summaries={summaries} rulebooks={rulebooks} />
      <section className="card pbp-card" aria-label="每一筆紀錄">
        <h2 className="card-title">每一筆紀錄（{data.total} 筆）</h2>
        {data.total === 0 ? (
          <p className="note">
            沒有符合的紀錄。大盤規則空手時不會開新的正式交易，上線初期正式紀錄是 0 筆。
          </p>
        ) : (
          <ResearchTable label="每一筆紀錄" headers={HEADERS}>
            {data.trades.map((trade) => (
              <TradeRow key={trade.id} trade={trade} rulebook={find(rulebooks, trade.rulebook_id, trade.version)} />
            ))}
          </ResearchTable>
        )}
        {pages > 1 && (
          <nav className="pbp-pager" aria-label="紀錄分頁">
            {state.page > 1 && (
              <Link href={playbookHref({ ...state, page: state.page - 1 })} scroll={false} className="button small">
                上一頁
              </Link>
            )}
            <span className="note num">
              第 {state.page} / {pages} 頁
            </span>
            {state.page < pages && (
              <Link href={playbookHref({ ...state, page: state.page + 1 })} scroll={false} className="button small">
                下一頁
              </Link>
            )}
          </nav>
        )}
      </section>
      <p className="note">{data.disclaimer}</p>
    </>
  );
}

export function RecordTab({ state, onChange }: { state: PageState; onChange: (next: PageState) => void }) {
  const { data, error, loading, previous, reload } = usePlaybookResource(
    JSON.stringify(recordQuery(state)),
    loadRecord,
  );
  const rules = useRulebooks();
  return (
    <>
      <PaperRecord />
      {/* Outside the answer: choosing a filter or a page must not take the control, its focus
          or the scroll position away while the next answer loads. */}
      <RecordFilters state={state} rules={rules.data} onChange={onChange} />
      <Resource data={data ?? previous} error={error} reload={reload}>
        {(record) => (
          <div className="pbp-answer" aria-busy={loading || undefined}>
            <RecordView data={record} rules={rules.data} state={state} />
          </div>
        )}
      </Resource>
    </>
  );
}
