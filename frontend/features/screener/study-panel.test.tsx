import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { ScreenerMeta, ScreenerStudyReport, ScreenerStudyResponse } from "@/lib/api/types";
import { PresetRecord } from "./preset-record";
import { StudyPanel } from "./study-panel";

/** A trimmed meta: only the labels the study rows resolve through. Test-only. */
const META: ScreenerMeta = {
  version: "screener_v1",
  factors: [
    { key: "momentum", label: "價格動能", kind: "score", group: "score", unit: "分", description: "", higher_is_better: true, inputs: [] },
  ],
  metrics: [
    { key: "inst_flow_ratio_20d", label: "法人 20 日買超佔成交量", group: "flow", unit: "%", decimals: 1, description: "", higher_is_better: true },
    { key: "revenue_yoy_pct", label: "營收年增率", group: "fundamental", unit: "%", decimals: 1, description: "", higher_is_better: true },
  ],
  groups: [],
  presets: [],
  industries: [],
};

const metric = (key: string, over: Record<string, unknown>): Record<string, unknown> => ({
  key,
  kind: "metric",
  horizon: 20,
  dates: 120,
  ic_mean: 0.02,
  ic_positive_share: 0.55,
  ic_early: 0.02,
  ic_late: 0.02,
  ic_t: 1,
  bucket_excess_pct: [0.5, 0.2, 0, -0.2, -0.5],
  spread_pct: 1,
  ...over,
});

/** A small literal study report; the cast keeps the fixture to the fields these tests read. */
const REPORT = {
  params: { step: 5, top_n: 50, buckets: 5, first_day: "2025-01-02", last_day: "2026-11-27" },
  metrics: [
    metric("inst_flow_ratio_20d", {
      ic_mean: 0.052,
      ic_positive_share: 0.62,
      ic_early: 0.061,
      ic_late: -0.038,
      ic_t: 3.4,
      bucket_excess_pct: [1.4, 0.7, 0.1, -0.4, -1.1],
      spread_pct: 2.5,
    }),
    metric("revenue_yoy_pct", { ic_t: 1.2, spread_pct: 1.1 }),
    { ...metric("momentum", { ic_mean: 0.041, ic_t: 2.2, spread_pct: 1.6 }), kind: "score" },
  ],
  presets: [
    { key: "money_flow", horizon: 20, dates: 96, excess_pct: 3.2, win_share: 0.68, excess_early_pct: 1.1, excess_late_pct: 2.1, independent_net_excess_pct: 2.4, independent_dates: 24, independent_win_share: 0.63 },
    { key: "money_flow", horizon: 60, dates: 48, excess_pct: 1.4, win_share: 0.6, excess_early_pct: 0.5, excess_late_pct: 0.9, independent_net_excess_pct: 0.8, independent_dates: 12, independent_win_share: 0.61 },
  ],
} as unknown as ScreenerStudyReport;

const STUDY = {
  report: REPORT,
  notes: ["IC 是歷史統計，樣本期間短時容易失真。", "五組差距為正不代表單一股票會漲。"],
} as unknown as ScreenerStudyResponse;

/** Same report without any metric row: the table has to say so. */
const EMPTY_STUDY = {
  report: { ...REPORT, metrics: [] },
  notes: [],
} as unknown as ScreenerStudyResponse;

/** The same report with down-market figures on the 20-day record and an equity curve. */
const MARKET_REPORT = {
  ...REPORT,
  presets: [
    {
      ...REPORT.presets[0],
      down_market_dates: 41,
      raw_down_market_pct: -1.35,
      excess_down_market_pct: 0.75,
    },
  ],
  curves: [
    {
      key: "money_flow",
      hold_sessions: 5,
      top_n: 50,
      rebalances: 19,
      points: [
        { day: "2025-01-02", equity: 1, benchmark: 1 },
        { day: "2025-06-02", equity: 1.18, benchmark: 1.06 },
        { day: "2026-11-27", equity: 1.42, benchmark: 1.11 },
      ],
      total_return_pct: 42,
      benchmark_return_pct: 11,
      excess_return_pct: 31,
      max_drawdown_pct: -6.5,
      benchmark_max_drawdown_pct: -9.25,
      avg_turnover: 0.35,
      cost_paid_pct: 1.4,
      periods: 19,
      period_win_share: 0.63,
    },
  ],
} as unknown as ScreenerStudyReport;

/** A curve fixture shared by the start-week tests. */
const CURVE = {
  key: "money_flow",
  hold_sessions: 5,
  top_n: 50,
  rebalances: 19,
  points: [
    { day: "2025-01-02", equity: 1, benchmark: 1 },
    { day: "2025-06-02", equity: 1.18, benchmark: 1.06 },
    { day: "2026-11-27", equity: 1.42, benchmark: 1.11 },
  ],
  total_return_pct: 42,
  benchmark_return_pct: 11,
  excess_return_pct: 31,
  max_drawdown_pct: -6.5,
  benchmark_max_drawdown_pct: -9.25,
  avg_turnover: 0.35,
  cost_paid_pct: 1.4,
  periods: 19,
  period_win_share: 0.63,
};

/** The same report with a design date on both records and out-of-sample figures. */
const DESIGNED_REPORT = {
  ...REPORT,
  presets: [
    { ...REPORT.presets[0], designed_on: "2025-06-02", after_design_dates: 37, excess_after_design_pct: 1.85 },
    { ...REPORT.presets[1], designed_on: "2025-06-02", after_design_dates: 18, excess_after_design_pct: -0.4 },
  ],
} as unknown as ScreenerStudyReport;

/** The same report with a design date but no sample dates after it yet. */
const PENDING_REPORT = {
  ...REPORT,
  presets: [{ ...REPORT.presets[0], designed_on: "2025-06-02", after_design_dates: 0, excess_after_design_pct: null }],
} as unknown as ScreenerStudyReport;

/** A curve that also carries the excess return for three start weeks. */
const START_REPORT = {
  ...REPORT,
  curves: [{ ...CURVE, start_excess_pct: [0.4, 1.2, -0.3] }],
} as unknown as ScreenerStudyReport;

/** The same curve with a single start week. */
const ONE_START_REPORT = {
  ...REPORT,
  curves: [{ ...CURVE, start_excess_pct: [0.8] }],
} as unknown as ScreenerStudyReport;

/** The same curve with an empty start-week list. */
const EMPTY_START_REPORT = {
  ...REPORT,
  curves: [{ ...CURVE, start_excess_pct: [] }],
} as unknown as ScreenerStudyReport;

/** The same report with the entry-rise figures on both records and a universe comparison. */
const ENTRY_REPORT = {
  ...REPORT,
  universe_entry_ret_pct: { "20": 0.1, "60": 4.8 },
  presets: REPORT.presets.map((row) => ({ ...row, entry_ret_20d_pct: 11.5, entry_ret_60d_pct: 21.6 })),
} as unknown as ScreenerStudyReport;

/** The same report with a 20-day entry rise close to the universe figure. */
const ENTRY_FLAT_REPORT = {
  ...REPORT,
  universe_entry_ret_pct: { "20": 0.1, "60": 4.8 },
  presets: REPORT.presets.map((row) => ({ ...row, entry_ret_20d_pct: 1.3, entry_ret_60d_pct: 11.5 })),
} as unknown as ScreenerStudyReport;

/** The same report with a 20-day entry rise somewhere in between. */
const ENTRY_MILD_REPORT = {
  ...REPORT,
  universe_entry_ret_pct: { "20": 0.1, "60": 4.8 },
  presets: REPORT.presets.map((row) => ({ ...row, entry_ret_20d_pct: 6.0, entry_ret_60d_pct: 20.9 })),
} as unknown as ScreenerStudyReport;

/** The same report with only the 20-day entry figure and no universe comparison. */
const ENTRY_ONLY_REPORT = {
  ...REPORT,
  presets: REPORT.presets.map((row) => ({ ...row, entry_ret_20d_pct: 11.5, entry_ret_60d_pct: null })),
} as unknown as ScreenerStudyReport;

const html = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node);

describe("PresetRecord", () => {
  it("renders nothing without a report, without a preset, or for a preset without a record", () => {
    expect(html(createElement(PresetRecord, { report: null, presetKey: "money_flow", presetLabel: "資金流入" }))).toBe("");
    expect(html(createElement(PresetRecord, { report: REPORT, presetKey: null, presetLabel: "資金流入" }))).toBe("");
    expect(html(createElement(PresetRecord, { report: REPORT, presetKey: "quiet_accumulation", presetLabel: "低調吸籌" }))).toBe("");
  });
  it("shows the excess figure, the win share and the verdict for a known preset", () => {
    const out = html(createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).toContain("+3.20%");
    expect(out).toContain("68%");
    expect(out).toContain("過去表現穩定優於平均");
    expect(out).toContain("平均超額報酬（比全體流動股平均）");
    expect(out).toContain('aria-label="資金流入的過去表現"');
    expect(out).toContain("（96 個取樣日）");
    expect(out).toContain("（48 個取樣日）");
    expect(out).toContain("不重疊 24 期");
    expect(out).toContain("+2.40%");
    expect(out).toContain("過去表現不代表未來");
  });
  it("shows the down-market line when the record carries those fields", () => {
    const out = html(
      createElement(PresetRecord, { report: MARKET_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("大盤下跌的 41 個取樣日：名單本身平均");
    expect(out).toContain("-1.35%");
    expect(out).toContain("+0.75%");
    expect(out).toContain("num tone-down");
  });
  it("leaves the down-market line out when the fields are missing", () => {
    const out = html(createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).not.toContain("大盤下跌的");
    expect(out).not.toContain("個取樣日：名單本身平均");
  });
  it("flags the record as in-sample when the rules were designed after looking at the history", () => {
    const out = html(
      createElement(PresetRecord, { report: DESIGNED_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain('<p class="note sc-record-insample">');
    expect(out).toContain("這組條件是 2025-06-02 看過這段歷史資料後才訂的");
    expect(out).toContain("所以下面的成績屬於「樣本內」，會偏樂觀；真正的考驗是訂下條件之後的日子。");
    expect(out).toContain("過去表現穩定優於平均（樣本內）");
  });
  it("says nothing about the design date when no record carries one", () => {
    const out = html(createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).not.toContain("sc-record-insample");
    expect(out).not.toContain("樣本內");
    expect(out).toContain("過去表現穩定優於平均");
  });
  it("shows the out-of-sample line when the record has sample dates after the design date", () => {
    const out = html(
      createElement(PresetRecord, { report: DESIGNED_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("訂下條件後的 37 個取樣日：平均超額");
    expect(out).toContain('class="tone-up">+1.85%');
    expect(out).toContain("訂下條件後的 18 個取樣日：平均超額");
    expect(out).toContain('class="tone-down">-0.40%');
  });
  it("says there is no computable sample yet when after_design_dates is 0", () => {
    const out = html(
      createElement(PresetRecord, { report: PENDING_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("訂下條件後還沒有可計算的取樣日");
    expect(out).not.toContain("訂下條件後的");
    expect(out).toContain("sc-record-insample");
  });
  it("leaves the entry-rise line out when the records carry no such figure", () => {
    const out = html(createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).not.toContain("sc-record-entry");
  });
  it("shows how far the picks had already risen when they were picked", () => {
    const out = html(
      createElement(PresetRecord, { report: ENTRY_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("sc-record-entry");
    expect(out).toContain("+11.5%");
    expect(out).toContain("+21.6%");
    expect(out).toContain("+0.1%");
    expect(out).toContain("+4.8%");
    expect(out).toContain("屬於已經漲了一段才入選的名單");
  });
  it("says the list had not risen much when the gap to the universe is small", () => {
    const out = html(
      createElement(PresetRecord, { report: ENTRY_FLAT_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("入選時大多還沒明顯上漲");
  });
  it("says the list had risen a little when the gap is in between", () => {
    const out = html(
      createElement(PresetRecord, { report: ENTRY_MILD_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("入選時已經小漲");
  });
  it("leaves out the 60-day and universe parts when those fields are missing", () => {
    const out = html(
      createElement(PresetRecord, { report: ENTRY_ONLY_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("+11.5%");
    expect(out).not.toContain("前 60 個交易日");
    expect(out).not.toContain("同期全體流動股");
  });
  it("shows the preset's record at longer list sizes", () => {
    const sized = {
      ...REPORT,
      params: { ...REPORT.params, top_n: 20 },
      preset_sizes: [
        { key: "money_flow", horizon: 20, top_n: 50, dates: 96, avg_count: 50, excess_pct: 3.9, win_share: 0.76, excess_early_pct: 1.1, excess_late_pct: 2.1 },
        { key: "money_flow", horizon: 20, top_n: 100, dates: 96, avg_count: 100, excess_pct: 4.5, win_share: 0.85, excess_early_pct: 1.4, excess_late_pct: 2.6 },
      ],
    } as unknown as ScreenerStudyReport;
    const out = html(createElement(PresetRecord, { report: sized, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).toContain("sc-record-sizes");
    expect(out).toContain("名單放寬");
    expect(out).toContain("+3.90%");
    expect(out).toContain("76%");
    expect(out).toContain("+4.50%");
    expect(out).toContain("85%");
  });
  it("says how many stocks were really listed and leaves the line out without preset_sizes", () => {
    const thin = {
      ...REPORT,
      params: { ...REPORT.params, top_n: 20 },
      preset_sizes: [
        { key: "money_flow", horizon: 20, top_n: 50, dates: 96, avg_count: 31, excess_pct: 3.9, win_share: 0.76, excess_early_pct: 1.1, excess_late_pct: 2.1 },
      ],
    } as unknown as ScreenerStudyReport;
    const out = html(createElement(PresetRecord, { report: thin, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).toContain("實際平均");
    expect(out).toContain("31");
    const plain = html(
      createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(plain).not.toContain("sc-record-sizes");
  });
});

describe("PresetCurve", () => {
  it("draws both series and the totals when the report has a curve for the preset", () => {
    const out = html(
      createElement(PresetRecord, { report: MARKET_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain('<figure class="sc-curve">');
    expect(out.match(/class="sc-curve-line sc-curve-bench"/g)).toHaveLength(1);
    expect(out.match(/class="sc-curve-line sc-curve-equity"/g)).toHaveLength(1);
    expect(out).toContain('role="img"');
    expect(out).toContain("+42.00%");
    expect(out).toContain("+11.00%");
    expect(out).toContain("最大回落 -6.50%（平均 -9.25%）");
    expect(out).toContain("換股 19 次，已扣交易成本共 -1.40%");
    expect(out).toContain("2025-01-02 至 2026-11-27");
  });
  it("renders no figure when the report has no curve", () => {
    const out = html(createElement(PresetRecord, { report: REPORT, presetKey: "money_flow", presetLabel: "資金流入" }));
    expect(out).not.toContain("sc-curve");
  });
  it("shows the start-week range when the curve carries those figures", () => {
    const out = html(
      createElement(PresetRecord, { report: START_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("晚 1 至 3 週開始買，比平均多 -0.30% 至 +1.20%");
  });
  it("uses the singular wording for a single start week", () => {
    const out = html(
      createElement(PresetRecord, { report: ONE_START_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(out).toContain("晚 1 週開始買，比平均多 +0.80%");
    expect(out).not.toContain("晚 1 至");
  });
  it("leaves the start-week line out when the field is missing or empty", () => {
    const missing = html(
      createElement(PresetRecord, { report: MARKET_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    const empty = html(
      createElement(PresetRecord, { report: EMPTY_START_REPORT, presetKey: "money_flow", presetLabel: "資金流入" }),
    );
    expect(missing).not.toContain("週開始買");
    expect(empty).not.toContain("週開始買");
  });
});

describe("StudyPanel", () => {
  it("renders nothing without a report", () => {
    expect(html(createElement(StudyPanel, { study: null, meta: META }))).toBe("");
  });
  it("resolves labels from the meta, tags inconsistent IC and lists the caveats", () => {
    const out = html(createElement(StudyPanel, { study: STUDY, meta: META }));
    expect(out).toContain("<details");
    expect(out).not.toContain("<details open");
    expect(out).toContain("法人 20 日買超佔成交量");
    expect(out).toContain("營收年增率");
    expect(out).toContain("價格動能");
    expect(out).toContain(">分數</span>");
    expect(out).toContain("前後不一致");
    expect(out).toContain("+0.052");
    expect(out).toContain("+2.50%");
    expect(out).toContain("+1.40%、+0.70%");
    expect(out.match(/class="sc-study-bar (tone-up|tone-down)"/g)).toHaveLength(15);
    expect(out).toContain("IC 是歷史統計，樣本期間短時容易失真。");
    expect(out).toContain("五組差距為正不代表單一股票會漲。");
  });
  it("says so when the chosen horizon has no rows", () => {
    const out = html(createElement(StudyPanel, { study: EMPTY_STUDY, meta: META }));
    expect(out).toContain("這個持有期間還沒有足夠的取樣日。");
    expect(out).not.toContain("sc-study-bar ");
  });
});
