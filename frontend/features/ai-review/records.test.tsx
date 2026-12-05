// @vitest-environment node
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AdviceOutcome, ReviewRecord, ReviewRecordDetail } from "@/lib/api/ai-review";
import { RecordDetail, RecordsTable } from "./records";

// React splits adjacent text nodes with comment markers; drop them so assertions read like the page.
const html = (node: React.ReactElement) => renderToStaticMarkup(node).replace(/<!--.*?-->/g, "");

const record = (overrides: Partial<ReviewRecord> = {}): ReviewRecord => ({
  id: "r-1",
  kind: "guide",
  channel: "web",
  symbol: "2330.TW",
  name: "台積電",
  as_of: "2026-11-03",
  created_at: "2026-11-03T09:12:44",
  model: "gpt-5",
  prompt_version: "v3",
  stance: "bullish",
  headline: "法人買超延續，趨勢結構仍強",
  stop_loss: 980,
  take_profit: 1120,
  horizon_days: 20,
  confidence: "高",
  signal_action: "increase",
  regime: "risk_on",
  reference_close: 1050,
  backdated: false,
  data_sufficient: true,
  outcomes: [],
  ...overrides,
});

const outcome = (overrides: Partial<AdviceOutcome> = {}): AdviceOutcome => ({
  advice_id: "r-1",
  horizon: 5,
  final: true,
  sessions: 5,
  entry_date: "2026-11-03",
  entry_close: 1050,
  last_date: "2026-11-10",
  last_close: 1083.61,
  return_pct: 3.21,
  benchmark_return_pct: 1.2,
  excess_pct: 2.01,
  max_gain_pct: 4.4,
  max_drawdown_pct: -1.1,
  hit_stop: false,
  hit_target: true,
  first_hit: "target",
  hit_date: "2026-11-09",
  corporate_action: false,
  evaluated_at: "2026-11-10T15:00:00",
  ...overrides,
});

const detail = (overrides: Partial<ReviewRecordDetail> = {}): ReviewRecordDetail => ({
  ...record(),
  judge_model: "claude",
  entry_price: 1050,
  signal_score: 0.72,
  text: "法人買超延續，趨勢結構仍強。\n回檔守穩 1000 元再考慮加碼。",
  evidence: { close: 1050, note: "法人買超" },
  outcomes: [outcome()],
  ...overrides,
});

const table = (records: ReviewRecord[], horizon = 5, selectedId: string | null = null) =>
  html(<RecordsTable records={records} horizon={horizon} selectedId={selectedId} onSelect={() => {}} />);

describe("RecordsTable", () => {
  it("links to the stock page and shows the stance, the return and the verdict", () => {
    const out = table([record({ outcomes: [outcome()] })]);
    expect(out).toContain("/stock/2330.TW");
    expect(out).toContain("台積電");
    expect(out).toContain("AI 判讀");
    expect(out).toContain("偏多");
    expect(out).toContain("偏多配置");
    expect(out).toContain("5日報酬");
    expect(out).toContain("+3.21%");
    expect(out).toContain("+2.01%");
    expect(out).toContain("方向正確");
    expect(out).toContain("air-verdict-hit");
  });

  it("marks a running window as 進行中 with the session count", () => {
    const out = table([record({ outcomes: [outcome({ final: false, sessions: 3, return_pct: 1.2 })] })]);
    expect(out).toContain("進行中");
    expect(out).toContain("（第 3 日）");
    expect(out).not.toContain("方向正確");
  });

  it("shows an em dash when the record has no outcome yet", () => {
    const out = table([record()]);
    expect(out).toContain("5日報酬");
    expect(out).toContain("—");
    expect(out).toContain("air-verdict-none");
  });

  it("flags a backdated record as 未列入", () => {
    const out = table([record({ backdated: true })]);
    expect(out).toContain("未列入");
    expect(out).toContain("回溯日期");
  });

  it("flags a record without enough data as 未列入", () => {
    const out = table([record({ data_sufficient: false })]);
    expect(out).toContain("未列入");
    expect(out).toContain("資料不足");
  });

  it("marks the selected row and its button", () => {
    const out = table([record()], 5, "r-1");
    expect(out).toContain("is-selected");
    expect(out).toContain('aria-pressed="true"');
  });

  it("shows the empty state", () => {
    const out = table([]);
    expect(out).toContain("還沒有記錄");
    expect(out).toContain("產生一次 AI 判讀、多空辯論或交易提案後，這裡就會出現。");
    expect(out).not.toContain("<table");
  });
});

describe("RecordDetail", () => {
  it("shows a skeleton while loading", () => {
    const out = html(<RecordDetail record={null} loading error={null} onClose={() => {}} />);
    expect(out).toContain("建議詳情");
    expect(out).toContain("skeleton block");
    expect(out).toContain("aria-hidden");
    expect(out).not.toContain("role=\"alert\"");
  });

  it("shows the error", () => {
    const out = html(<RecordDetail record={null} loading={false} error="載入失敗，稍後再試。" onClose={() => {}} />);
    expect(out).toContain("載入失敗，稍後再試。");
    expect(out).toContain('role="alert"');
    expect(out).toContain("callout info");
  });

  it("shows the facts, the text, the price level and the evidence", () => {
    const out = html(<RecordDetail record={detail()} loading={false} error={null} onClose={() => {}} />);
    expect(out).toContain("2330 台積電・AI 判讀");
    expect(out).toContain('class="air-fact"');
    expect(out).toContain("資料日");
    expect(out).toContain("2026-11-03");
    expect(out).toContain("2026-11-03 09:12");
    expect(out).toContain("gpt-5／評審 claude");
    expect(out).toContain("提示詞版本");
    expect(out).toContain("v3");
    expect(out).toContain("進場價");
    expect(out).toContain("1,120");
    expect(out).toContain("20 日");
    expect(out).toContain("法人買超延續，趨勢結構仍強");
    expect(out).toContain("air-text");
    expect(out).toContain("先到目標價 11/09");
    expect(out).toContain("（進行中）" === "（進行中）" ? "5 日" : "5 日");
    expect(out).toContain("當時給模型看的資料");
    expect(out).toContain("<details");
    expect(out).toContain("關閉");
  });

  it("hides the headline when the text already starts with it", () => {
    const repeated = html(<RecordDetail record={detail()} loading={false} error={null} onClose={() => {}} />);
    expect(repeated).toContain("法人買超延續，趨勢結構仍強");
    expect(repeated).not.toContain("air-headline");

    const other = html(
      <RecordDetail
        record={detail({ headline: "外資連買，法人動向轉多", text: "法人買超延續，趨勢結構仍強。" })}
        loading={false}
        error={null}
        onClose={() => {}}
      />,
    );
    expect(other).toContain("air-headline");
    expect(other).toContain("外資連買，法人動向轉多");
  });

  it("notes when there is no outcome yet", () => {
    const out = html(<RecordDetail record={detail({ outcomes: [] })} loading={false} error={null} onClose={() => {}} />);
    expect(out).toContain("還沒有成效資料，下一個交易日收盤後開始計算。");
    expect(out).not.toContain("air-outcome-table");
  });
});
