import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/components/watchlist-star", () => ({
  WatchlistStar: ({ symbol }: { symbol: string }) => createElement("span", { "data-star": symbol }),
}));

import { BacktestViewSwitch } from "@/features/backtest/backtest-switch";
import type { LabMeta, StrategyRun } from "@/lib/api/strategy-lab-types";
import { labGate, parseView, QUICK_DEFAULT } from "./lab-logic";
import { StrategyLabView, type StrategyLabViewProps } from "./strategy-lab-section";

const META: LabMeta = {
  llm_enabled: true,
  panel: { available: true, version: "v1", as_of: "2026-12-04", first_day: "2020-01-02", sample_dates: 312 },
  metrics: [],
  min_history_dates: {},
  hold_choices: [20],
  top_min: 5,
  top_max: 50,
  max_filters: 8,
  max_goal: 200,
  notes: [],
};

const RUN: StrategyRun = {
  id: "run-1",
  user_id: "u1",
  created_at: "2026-12-06T09:05:00Z",
  status: "rejected",
  source: "ai",
  goal: "找一定會漲的股票",
  model: "m",
  attempts: 1,
  proposal: null,
  errors: ["條件無法驗證"],
  spec: null,
  result: null,
  verdict: null,
  error: null,
  started_at: null,
  finished_at: null,
  tried_before: 0,
};

const DONE: StrategyRun = {
  ...RUN,
  id: "run-2",
  status: "done",
  goal: "低本益比的股票",
  errors: [],
  spec: {
    name: "低本益比價值",
    filters: [{ key: "pe", label: "本益比", unit: "", min: null, max: 12, equals: null }],
    sort: "yield",
    sort_label: "殖利率",
    order: "desc",
    top_n: 20,
    hold_sessions: 20,
    rationale: "便宜且配息",
    fingerprint: "abc",
  },
  result: {
    panel_version: "v1",
    as_of: "2026-12-04",
    first_day: "2020-01-02",
    last_day: "2026-12-04",
    sample_dates: 312,
    history_dates: 312,
    limited_by: [],
    dates_with_picks: 300,
    avg_picks: 18,
    horizons: [],
    curve: null,
    latest_picks: [{ symbol: "2330.TW", name: "台積電" }],
    notes: [],
  },
  verdict: { level: "pass", headline: "通過全部檢查", checks: [], caveats: [] },
};

function render(over: Partial<StrategyLabViewProps> = {}): string {
  const props: StrategyLabViewProps = {
    gate: "ready",
    meta: META,
    goal: "",
    submitting: false,
    error: null,
    run: null,
    timedOut: false,
    history: { items: [], total: 0 },
    selectedId: null,
    onGoalChange: () => {},
    onSubmit: () => {},
    onSelect: () => {},
    presets: [
      {
        key: "revenue_surprise",
        label: "營收驚奇",
        description: "研究用說明",
        sort: "surprise",
        order: "desc",
        filters: [{ key: "avg_turnover_20d", min: 50_000_000 }],
        columns: [],
      },
    ],
    quick: QUICK_DEFAULT,
    quickSubmitting: false,
    quickError: null,
    onQuickChange: () => {},
    onQuickSubmit: () => {},
    ...over,
  };
  return renderToStaticMarkup(createElement(StrategyLabView, props));
}

describe("StrategyLabView", () => {
  it("idle: intro, stored-history line, examples, enabled-looking form, closing note", () => {
    const html = render({ goal: "低本益比" });
    expect(html).toContain("AI 只負責把你的需求寫成篩選條件");
    expect(html).toContain("歷史到 2026-12-04，共 312 個取樣日");
    expect(html).toContain("法人連續買超、營收持續成長的中小型股");
    expect(html).toContain("低本益比、高殖利率、波動小的股票");
    expect(html).toContain("近期股價轉強、成交量放大的股票");
    expect(html).toContain("4/200");
    expect(html).toContain('maxLength="200"');
    expect(html).toContain("請 AI 寫成條件並回測");
    expect(html).not.toContain("role=\"alert\"");
    expect(html).not.toContain("AI 正在把你的需求");
    expect(html).toContain("研究工具，不構成投資建議。通過檢查只代表過去這段期間的表現，不代表未來。");
    // the submit button is enabled when there is text
    expect(html).toMatch(/<button type="submit" class="button primary">請 AI/);
  });

  it("empty goal keeps the submit button disabled", () => {
    expect(render({ goal: "  " })).toMatch(/<button type="submit" class="button primary" disabled="">請 AI/);
  });

  it("ready-made combinations can be run without typing, also with the AI off", () => {
    const meta = { ...META, llm_enabled: false };
    const html = render({ gate: labGate(true, meta), meta });
    expect(html).toContain("營收驚奇");
    expect(html).toContain("仍可直接回測現成組合");
    expect(html).toMatch(/<button type="submit" class="button primary">直接回測現成組合<\/button>/);
  });

  it("words the market rule as the market card's own", () => {
    expect(render()).not.toContain("同一套規則");
    const html = render({ quick: { ...QUICK_DEFAULT, marketRule: true } });
    expect(html).toContain("同一套規則：加權指數連 3 日跌破 60 日均線出場、連 3 日站上進場");
  });

  it("the combinations stay off without the stored history or a Google session", () => {
    const off = /<button type="submit" class="button primary" disabled="">直接回測現成組合/;
    expect(render({ gate: "panel" })).toMatch(off);
    expect(render({ gate: "guest", meta: null })).toMatch(off);
  });

  it("history not ready: notice and the form is disabled", () => {
    const meta = { ...META, panel: { ...META.panel, available: false, as_of: null } };
    const html = render({ gate: labGate(true, meta), meta, goal: "x" });
    expect(html).toContain("歷史資料還在準備中");
    expect(html).not.toContain("歷史到");
    expect(html).toContain("<textarea");
    expect(html).toMatch(/<textarea[^>]*disabled=""/);
    expect(html).toMatch(/<button type="submit" class="button primary" disabled="">請 AI/);
  });

  it("AI off: notice and the form is disabled", () => {
    const meta = { ...META, llm_enabled: false };
    const html = render({ gate: labGate(true, meta), meta, goal: "x" });
    expect(html).toContain("尚未設定 AI 模型");
    expect(html).toMatch(/<textarea[^>]*disabled=""/);
  });

  it("no metric history: the short-history details stay hidden", () => {
    expect(render()).not.toContain("哪些指標的歷史比較短");
    const meta: LabMeta = {
      ...META,
      metrics: [
        {
          key: "pe",
          label: "本益比",
          group: "value",
          unit: "倍",
          kind: "number",
          description: "股價相對每股盈餘",
          history_from: null,
          history_dates: null,
        },
      ],
    };
    expect(render({ meta })).not.toContain("哪些指標的歷史比較短");
  });

  it("metrics with a short history are listed in the details", () => {
    const meta: LabMeta = {
      ...META,
      panel: { ...META.panel, sample_dates: 67 },
      min_history_dates: { "5": 7, "20": 22, "60": 62 },
      metrics: [
        {
          key: "market_cap",
          label: "市值",
          group: "size",
          unit: "億元",
          kind: "number",
          description: "股票市場價值",
          history_from: "2026-11-27",
          history_dates: 2,
        },
        {
          key: "pe",
          label: "本益比",
          group: "value",
          unit: "倍",
          kind: "number",
          description: "股價相對每股盈餘",
          history_from: "2025-11-21",
          history_dates: 51,
        },
        {
          key: "ret_20",
          label: "近 20 日報酬",
          group: "momentum",
          unit: "%",
          kind: "number",
          description: "近 20 個交易日的報酬",
          history_from: "2025-07-28",
          history_dates: 67,
        },
      ],
    };
    const html = render({ meta });
    expect(html).toContain("哪些指標的歷史比較短");
    expect(html).toContain("歷史還不夠、暫時不能回測：</strong>市值");
    expect(html).toContain("本益比（51 個取樣日，2025-11-21 起）");
    expect(html).not.toContain("近 20 日報酬（");
  });

  it("API-key session: sign-in note", () => {
    const html = render({ gate: labGate(false, null), meta: null });
    expect(html).toContain("需要以 Google 帳戶登入");
  });

  it("submitting: status line, disabled button and example buttons", () => {
    const html = render({ goal: "低本益比", submitting: true });
    expect(html).toContain("AI 正在把你的需求寫成條件，接著回測，全部約 1–3 分鐘");
    expect(html).toMatch(/<button type="submit" class="button primary" disabled="">請 AI/);
    expect(html).toMatch(/<button type="button" class="lab-example" disabled="">/);
  });

  it("error: role=alert with the message, the typed goal stays", () => {
    const html = render({ goal: "我打的字", error: "今日 AI 次數已用完" });
    expect(html).toMatch(/<p class="lab-error" role="alert">今日 AI 次數已用完<\/p>/);
    expect(html).toContain("我打的字");
  });

  it("a rejected run shows the rejection and no result", () => {
    const html = render({ run: RUN, selectedId: "run-1" });
    expect(html).toContain("AI 的提案不合規定，沒有執行回測");
    expect(html).toContain("條件無法驗證");
  });

  it("a done run shows the verdict and the history beside it", () => {
    const html = render({
      run: DONE,
      selectedId: "run-2",
      history: {
        total: 1,
        items: [
          {
            id: "run-2",
            created_at: "2026-12-06T09:05:00Z",
            status: "done",
            source: "ai",
            goal: "低本益比的股票",
            name: "低本益比價值",
            level: "pass",
            headline: "通過全部檢查",
            excess_return_pct: 3.2,
            total_return_pct: 10,
          },
        ],
      },
    });
    expect(html).toContain("通過全部檢查");
    expect(html).toContain("低本益比價值");
    expect(html).toContain('aria-current="true"');
    expect(html).toContain("共 1 筆");
  });

  it("a timed-out pending run says it can be reopened from the history", () => {
    const html = render({ run: { ...DONE, status: "running", result: null, verdict: null }, timedOut: true });
    expect(html).toContain("可以先離開");
    expect(html).toContain("歷史紀錄");
  });
});

describe("BacktestViewSwitch", () => {
  const render2 = (view: "single" | "lab") =>
    renderToStaticMarkup(createElement(BacktestViewSwitch, { view, params: null }));

  it("marks the lab as current for ?view=lab", () => {
    const html = render2(parseView("lab"));
    expect(html).toMatch(/href="\/backtest\?view=lab"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/backtest\?view=lab"/);
    expect(html).toContain("單一個股回測");
    expect(html).toContain("選股策略實驗室");
  });

  it("marks the single-stock page as current by default", () => {
    const html = render2(parseView(null));
    expect(html).toMatch(/href="\/backtest"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/backtest"/);
  });
});
