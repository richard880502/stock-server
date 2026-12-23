import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/components/watchlist-star", () => ({
  WatchlistStar: ({ symbol }: { symbol: string }) => createElement("span", { "data-star": symbol }),
}));

import type { StudyCurve } from "@/lib/api/types";
import type {
  StrategyHorizon,
  StrategyResult,
  StrategyRun,
  StrategySpec,
  StrategyVerdict,
} from "@/lib/api/strategy-lab-types";
import {
  limitedText,
  StrategyNumbers,
  StrategyRejected,
  StrategyRules,
  StrategyRunView,
  StrategyVerdictCard,
} from "./strategy-result";

/** A complete curve: three points is enough for the figure to render. */
const CURVE: StudyCurve = {
  key: "money_flow",
  hold_sessions: 20,
  top_n: 20,
  rebalances: 24,
  points: [
    { day: "2025-01-02", equity: 1, benchmark: 1 },
    { day: "2025-07-01", equity: 1.0812, benchmark: 1.021 },
    { day: "2026-01-02", equity: 1.1234, benchmark: 1.035 },
  ],
  total_return_pct: 12.34,
  benchmark_return_pct: 3.5,
  excess_return_pct: 8.84,
  max_drawdown_pct: -7.5,
  benchmark_max_drawdown_pct: -4.25,
  avg_turnover: 0.42,
  cost_paid_pct: 1.234,
  periods: 24,
  period_win_share: 0.6875,
};

const HORIZONS: StrategyHorizon[] = [
  {
    horizon: 20,
    dates: 240,
    avg_count: 19.4,
    raw_return_pct: 9.5,
    excess_pct: 6.2,
    median_excess_pct: 5.1,
    win_share: 0.62,
    excess_early_pct: 3.1,
    excess_late_pct: 2.4,
    worst_excess_pct: -12.3,
    down_market_dates: 41,
    excess_down_market_pct: -0.8,
    raw_down_market_pct: -2.1,
  },
  {
    horizon: 60,
    dates: 96,
    avg_count: 18.8,
    raw_return_pct: 14.2,
    excess_pct: 8.9,
    median_excess_pct: 7.4,
    win_share: 0.71,
    excess_early_pct: null,
    excess_late_pct: null,
    worst_excess_pct: -18.6,
    down_market_dates: 17,
    excess_down_market_pct: null,
    raw_down_market_pct: null,
  },
];

const RESULT: StrategyResult = {
  panel_version: "strategy_lab_v1",
  as_of: "2026-01-02",
  first_day: "2025-01-02",
  last_day: "2026-01-02",
  sample_dates: 240,
  history_dates: 240,
  limited_by: [],
  dates_with_picks: 198,
  avg_picks: 19.4,
  horizons: HORIZONS,
  curve: CURVE,
  latest_picks: [
    { symbol: "2330.TW", name: "台積電" },
    { symbol: "2317.TW", name: "鴻海" },
  ],
  notes: ["回測以收盤價成交，未考慮滑價。"],
};

const SPEC: StrategySpec = {
  name: "法人動能前 20 檔",
  filters: [
    {
      key: "inst_flow_ratio_20d",
      label: "法人 20 日買超佔成交量",
      unit: "%",
      min: 1.5,
      max: null,
      equals: null,
    },
    { key: "pe_ratio", label: "本益比", unit: "倍", min: null, max: 20, equals: null },
    { key: "is_dividend", label: "有配息", unit: "", min: null, max: null, equals: true },
  ],
  sort: "inst_flow_ratio_60d",
  sort_label: "法人 60 日買超",
  order: "desc",
  top_n: 20,
  hold_sessions: 20,
  rationale: "法人連續買超且動能為正的股票，短期容易延續。",
  fingerprint: "fp-0001",
};

const VERDICT: StrategyVerdict = {
  level: "weak",
  headline: "超額報酬為正，但取樣日偏少",
  checks: [
    { code: "sample", ok: true, text: "取樣日 240 天，超過 120 天的下限" },
    { code: "excess", ok: false, text: "超額報酬未通過 0% 檢定" },
  ],
  caveats: ["回測期間包含一次系統性風險事件"],
};

const BASE_RUN: StrategyRun = {
  id: "run-1",
  user_id: "u-1",
  created_at: "2026-02-01T08:00:00",
  status: "done",
  source: "ai",
  goal: "幫我找法人一直在買的股票",
  model: "test-model",
  attempts: 1,
  proposal: null,
  errors: [],
  spec: SPEC,
  result: RESULT,
  verdict: VERDICT,
  error: null,
  started_at: "2026-02-01T08:00:05",
  finished_at: "2026-02-01T08:01:00",
  tried_before: 0,
};

const run = (over: Partial<StrategyRun>): StrategyRun => ({ ...BASE_RUN, ...over });

describe("StrategyRules", () => {
  it("writes every filter and the ranking sentence", () => {
    const html = renderToStaticMarkup(createElement(StrategyRules, { spec: SPEC }));
    expect(html).toContain("法人動能前 20 檔");
    expect(html).toContain("法人 20 日買超佔成交量 至少 1.5%");
    expect(html).toContain("本益比 不超過 20 倍");
    expect(html).toContain("有配息：是");
    expect(html).toContain("依「法人 60 日買超」由高到低排序，取前 20 檔，每 4 週換股一次");
    expect(html).toContain("AI 的說明：法人連續買超且動能為正的股票，短期容易延續。");
  });

  it("says so when there is no filter at all", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRules, { spec: { ...SPEC, filters: [], rationale: "" } }),
    );
    expect(html).toContain("沒有篩選條件");
    expect(html).toContain("選股範圍：全市場");
    expect(html).not.toContain("至少");
    expect(html).not.toContain("AI 的說明：");
  });
});

describe("StrategyRejected", () => {
  it("lists every error and counts the retries", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRejected, {
        run: run({ status: "rejected", attempts: 3, errors: ["條件重疊", "排序值不存在"] }),
      }),
    );
    expect(html).toContain("AI 的提案不合規定，沒有執行回測");
    expect(html).toContain("系統檢查後發現以下問題（AI 一共寫了 3 次，仍未通過）：");
    expect(html).toContain("條件重疊");
    expect(html).toContain("排序值不存在");
  });

  it("uses the short sentence on the first attempt", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRejected, { run: run({ status: "rejected", attempts: 1, errors: ["條件重疊"] }) }),
    );
    expect(html).toContain("系統檢查後發現以下問題：");
    expect(html).not.toContain("AI 一共寫了");
  });

  it("says so when the proposal was empty", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRejected, { run: run({ status: "rejected", errors: [] }) }),
    );
    expect(html).toContain("沒有收到可用的提案內容");
  });
});

describe("StrategyRunView", () => {
  it("shows the waiting sentence and no numbers while running", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRunView, { run: run({ status: "running", result: null, verdict: null }) }),
    );
    expect(html).toContain("你的需求：幫我找法人一直在買的股票");
    expect(html).toContain("回測中：系統正在用固定的回測程式計算，通常約 1–3 分鐘，");
    expect(html).not.toContain("lab-numbers");
    expect(html).not.toContain("期間報酬");
  });

  it("uses the queued wording before the run starts", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRunView, { run: run({ status: "queued", result: null, verdict: null }) }),
    );
    expect(html).toContain("排隊中：系統正在用固定的回測程式計算，通常約 1–3 分鐘，");
  });

  it("shows the failure reason", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRunView, {
        run: run({ status: "failed", result: null, verdict: null, error: "資料來源逾時" }),
      }),
    );
    expect(html).toContain("回測沒有完成：資料來源逾時");
    expect(html).not.toContain("lab-numbers");
  });

  it("falls back when the failure has no reason", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRunView, {
        run: run({ status: "failed", result: null, verdict: null, error: null }),
      }),
    );
    expect(html).toContain("回測沒有完成：原因不明");
  });

  it("renders the whole done run without throwing", () => {
    expect(() => renderToStaticMarkup(createElement(StrategyRunView, { run: BASE_RUN }))).not.toThrow();
  });

  it("shows the limited sentence only when a metric starts late", () => {
    const limited = run({
      result: {
        ...RESULT,
        history_dates: 67,
        limited_by: [{ key: "pe_ratio", label: "本益比", first_day: "2025-03-03" }],
      },
    });
    expect(renderToStaticMarkup(createElement(StrategyRunView, { run: limited }))).toContain(
      "「本益比」從 2025-03-03 才有資料，所以這個策略從那天開始回測（全部歷史有 67 個取樣日）。",
    );
    expect(renderToStaticMarkup(createElement(StrategyRunView, { run: BASE_RUN }))).not.toContain(
      "才有資料",
    );
  });
});

describe("limitedText", () => {
  it("is empty when nothing is limited", () => {
    expect(limitedText(RESULT)).toBe("");
  });

  it("names one metric and the whole history", () => {
    expect(
      limitedText({
        ...RESULT,
        history_dates: 67,
        limited_by: [{ key: "pe_ratio", label: "本益比", first_day: "2025-03-03" }],
      }),
    ).toBe("「本益比」從 2025-03-03 才有資料，所以這個策略從那天開始回測（全部歷史有 67 個取樣日）。");
  });

  it("joins two metrics", () => {
    expect(
      limitedText({
        ...RESULT,
        history_dates: 67,
        limited_by: [
          { key: "pe_ratio", label: "本益比", first_day: "2025-03-03" },
          { key: "dividend_yield", label: "殖利率", first_day: "2025-03-03" },
        ],
      }),
    ).toBe("「本益比」、「殖利率」從 2025-03-03 才有資料，所以這個策略從那天開始回測（全部歷史有 67 個取樣日）。");
  });

  it("drops the history count when it is unknown", () => {
    expect(
      limitedText({
        ...RESULT,
        history_dates: null,
        limited_by: [{ key: "pe_ratio", label: "本益比", first_day: "2025-03-03" }],
      }),
    ).toBe("「本益比」從 2025-03-03 才有資料，所以這個策略從那天開始回測。");
  });
});

describe("StrategyVerdictCard", () => {
  it("shows the level, the headline, the marks and the screen-reader text", () => {
    const html = renderToStaticMarkup(createElement(StrategyVerdictCard, { verdict: VERDICT }));
    expect(html).toContain("lab-verdict-warn");
    expect(html).toContain("有疑慮");
    expect(html).toContain("超額報酬為正，但取樣日偏少");
    expect(html).toContain("✓");
    expect(html).toContain("✕");
    expect(html).toContain("符合：");
    expect(html).toContain("不符合：");
    expect(html).toContain("取樣日 240 天，超過 120 天的下限");
    expect(html).toContain("超額報酬未通過 0% 檢定");
    expect(html).toContain("回測期間包含一次系統性風險事件");
  });
});

describe("StrategyNumbers", () => {
  it("links every listed stock and gives it a watchlist star", () => {
    const html = renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT }));
    for (const pick of RESULT.latest_picks) {
      expect(html).toContain(`href="/stock/${pick.symbol}"`);
      expect(html).toContain(`data-star="${pick.symbol}"`);
    }
  });

  it("labels every statistic", () => {
    const html = renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT, name: SPEC.name }));
    for (const label of [
      "期間報酬（已扣成本）",
      "同期全體流動股平均",
      "超額報酬",
      "最大回落",
      "全體平均的最大回落",
      "贏過平均的期間比例",
      "每次換股比例",
      "累計交易成本",
    ]) {
      expect(html).toContain(label);
    }
    expect(html).toContain("+12.34%");
    expect(html).toContain("+3.50%");
    expect(html).toContain("+8.84%");
    expect(html).toContain("-7.50%");
    expect(html).toContain("-4.25%");
    expect(html).toContain("69%");
    expect(html).toContain("共 24 期");
    expect(html).toContain("42%");
    expect(html).toContain("1.23%");
  });

  it("describes the sample in words", () => {
    const html = renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT }));
    expect(html).toContain("回測期間");
    expect(html).toContain("2025-01-02");
    expect(html).toContain("2026-01-02");
    expect(html).toContain("個取樣日");
    expect(html).toContain("198");
    expect(html).toContain("19.4");
    expect(html).toContain("回測以收盤價成交，未考慮滑價。");
    expect(html).not.toContain("才有資料");
  });

  it("draws the curve without throwing", () => {
    expect(() =>
      renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT, name: SPEC.name })),
    ).not.toThrow();
  });

  it("shows one row per horizon", () => {
    const html = renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT }));
    expect(html).toContain("不同持有天數的平均表現（每個取樣日買進後持有）");
    expect(html).toContain("20 個交易日");
    expect(html).toContain("60 個交易日");
    expect(html).toContain("+9.50%");
    expect(html).toContain("+6.20%");
    expect(html).toContain("62%");
    expect(html).toContain("+3.10%");
    expect(html).toContain("+2.40%");
    expect(html).toContain("-0.80%");
    expect(html).toContain("+14.20%");
    expect(html).toContain("71%");
    expect(html).toContain("—");
  });

  it("links every pick and drops the exchange suffix", () => {
    const html = renderToStaticMarkup(createElement(StrategyNumbers, { result: RESULT }));
    expect(html).toContain("最新一個取樣日（2026-01-02）會選出的股票");
    expect(html).toContain('href="/stock/2330.TW"');
    expect(html).toContain("台積電（2330）");
    expect(html).toContain('href="/stock/2317.TW"');
    expect(html).toContain("鴻海（2317）");
    expect(html).toContain("這是條件在過去某一天的篩選結果，不是買進建議。");
  });

  it("explains the missing curve", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyNumbers, { result: { ...RESULT, curve: null } }),
    );
    expect(html).toContain("選得出股票的日子太少，畫不出資金曲線。");
    expect(html).not.toContain("lab-stat-grid");
    expect(html).not.toContain("期間報酬");
  });

  it("explains the empty list", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyNumbers, { result: { ...RESULT, latest_picks: [] } }),
    );
    expect(html).toContain("這一天沒有股票符合條件。");
    expect(html).not.toContain("lab-pick-list");
  });
});

describe("what a result must admit", () => {
  const view = (spec: StrategySpec, result: Partial<StrategyResult> = {}) =>
    renderToStaticMarkup(
      createElement(StrategyRunView, { run: run({ spec, result: { ...RESULT, ...result }, verdict: VERDICT }) }),
    );
  const filtered: StrategySpec = { ...SPEC, market_filter: { kind: "index_above_ma", window: 60, confirm: 3 } };

  it("marks a result of the old market rule, also one without a curve", () => {
    for (const result of [{}, { curve: null, market_timing: null }]) {
      const html = view(filtered, result);
      expect(html).toContain("大盤擇時（舊版規則）");
      expect(html).toContain("重新送出同樣的條件會用新規則重算");
    }
    expect(view(filtered, { market_rule_version: 2 })).not.toContain("舊版");
    expect(view(SPEC)).not.toContain("舊版");
  });

  it("says when the ranking was designed on the same history", () => {
    for (const sort of ["surprise", "chips", "potential"]) {
      expect(view({ ...SPEC, sort })).toContain("不能當成獨立驗證");
    }
    expect(view(SPEC)).not.toContain("不能當成獨立驗證");
  });
});

describe("market phases, universe and timing", () => {
  const timed: StrategyResult = {
    ...RESULT,
    market_weighting: "equal",
    market_timing: { exits: 2.5, reentries: 2, cash_share: 0.25, latest_invested: false },
    offsets: [-1, 1].map((offset) => ({
      offset: offset > 0 ? 1 : 0,
      first_trade: "2025-01-02",
      total_return_pct: 10 + offset,
      benchmark_return_pct: 3,
      excess_return_pct: 7 + offset,
      max_drawdown_pct: -20 + offset,
      exits: 2,
      reentries: 2,
      cash_share: 0.25,
    })),
    phases: [
      {
        direction: "down",
        start: "2025-01-02",
        end: "2025-07-01",
        market_return_pct: -30.52,
        strategy_return_pct: -1.88,
        excess_pct: 28.64,
        strategy_min_pct: -5.5,
        strategy_max_pct: 1.25,
      },
    ],
  };
  const render = (result: StrategyResult) =>
    renderToStaticMarkup(createElement(StrategyNumbers, { result }));

  it("shows the phase table and how many periods were in cash", () => {
    const html = render(timed);
    expect(html).toContain("大盤＝流動股等權重");
    expect(html).toContain("下跌");
    expect(html).toContain("-30.52%");
    expect(html).toContain("+28.64%");
    expect(html).toContain("平均出場 2.5 次、重新進場 2 次，持有現金的時間占 25%");
    expect(html).toContain("2 種起始週各回測一次後的平均");
    expect(html).toContain("超額報酬 +6.00% 到 +8.00%");
    expect(html).toContain("-5.50%");
    expect(html).toContain("這一天應持有現金");
  });

  it("still words the periods in cash of an older run", () => {
    const old = { ...timed, offsets: [], market_timing: { periods: 16, cash_periods: 4, latest_invested: true } };
    const html = render(old);
    expect(html).toContain("16 個持有期間中，有 4 期持有現金");
    expect(html).not.toContain("起始週");
  });

  it("leaves a run stored before these existed as it was", () => {
    const html = render(RESULT);
    expect(html).not.toContain("大盤＝");
    expect(html).not.toContain("持有現金");
  });

  it("says the universe and the timing rule with the other rules", () => {
    const html = renderToStaticMarkup(
      createElement(StrategyRules, {
        spec: {
          ...SPEC,
          universe: "tech",
          market_filter: { kind: "index_above_ma", window: 60, confirm: 3 },
        },
      }),
    );
    expect(html).toContain("科技股（半導體");
    expect(html).toContain("連 3 日跌破 60 日均線出場、連 3 日站上進場");
    const plain = renderToStaticMarkup(createElement(StrategyRules, { spec: SPEC }));
    expect(plain).toContain("選股範圍：全市場");
    expect(plain).toContain("不使用");
  });

  it("names the chosen industries, and nothing when there are none", () => {
    const rules = (industries?: string[]) =>
      renderToStaticMarkup(createElement(StrategyRules, { spec: { ...SPEC, industries } }));
    expect(rules(["通信網路業", "半導體業"])).toContain("產業：通信網路業、半導體業");
    expect(rules([])).not.toContain("產業：");
    expect(rules()).not.toContain("產業：");
  });

  it("shows the defensive list and when it is the one to hold", () => {
    const rules = renderToStaticMarkup(
      createElement(StrategyRules, {
        spec: {
          ...SPEC,
          market_filter: {
            kind: "index_above_ma",
            window: 60,
            confirm: 3,
            otherwise: {
              filters: [],
              sort: "volatility_60d",
              sort_label: "60 日波動率",
              order: "asc",
              top_n: 10,
              universe: "non_tech",
            },
          },
        },
      }),
    );
    expect(rules).toContain("出場期間改持防守名單");
    expect(rules).toContain("防守名單：非科技股；沒有篩選條件；依「60 日波動率」由低到高排序，取前 10 檔");
    const html = render({ ...timed, latest_defensive_picks: [{ symbol: "2412.TW", name: "中華電" }] });
    expect(html).toContain("應持有下面的防守名單");
    expect(html).toContain("中華電（2412）");
    expect(html).not.toContain("持有現金的時間占");
  });
});
