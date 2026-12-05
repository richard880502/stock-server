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
