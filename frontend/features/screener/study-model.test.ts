import { describe, expect, it } from "vitest";
import type {
  ScreenerStudyReport,
  StudyCurve,
  StudyCurvePoint,
  StudyMetricRecord,
  StudySelectionRecord,
  StudySizeRecord,
} from "@/lib/api/types";
import {
  STUDY_HORIZONS,
  VERDICT_TEXT,
  bucketBars,
  curveGeometry,
  formatIc,
  formatShare,
  formatStudyPct,
  icInconsistent,
  presetCurve,
  presetRecord,
  presetSizes,
  selectionVerdict,
  studyRows,
  THIN_SAMPLE_DATES,
  thinSample,
  verdictTone,
} from "./study-model";

const params = {
  step: 1,
  lag: 1,
  horizons: [5, 20, 60],
  buckets: 5,
  min_turnover: 2000,
  top_n: 20,
  cost_pct: 0.3,
  early_share: 0.5,
  first_day: "2024-01-02",
  last_day: "2024-06-28",
  split_day: "2024-04-01",
  sample_dates: 120,
};

const record = (overrides: Partial<StudySelectionRecord> = {}): StudySelectionRecord => ({
  key: "momentum",
  horizon: 20,
  dates: 120,
  avg_count: 10,
  first_day: "2024-01-02",
  last_day: "2024-06-28",
  excess_pct: 1,
  median_excess_pct: 0.8,
  win_share: 0.6,
  hit_share: 0.5,
  excess_early_pct: 0.5,
  excess_late_pct: 0.5,
  worst_excess_pct: -3,
  raw_return_pct: 4,
  independent_dates: 10,
  independent_net_excess_pct: 0.4,
  independent_win_share: 0.55,
  ...overrides,
});

const metric = (overrides: Partial<StudyMetricRecord> = {}): StudyMetricRecord => ({
  kind: "metric",
  key: "momentum_20",
  horizon: 20,
  dates: 120,
  names: 800,
  first_day: "2024-01-02",
  last_day: "2024-06-28",
  ic_mean: 0.02,
  ic_ir: 0.3,
  ic_t: 2.5,
  ic_positive_share: 0.55,
  ic_early: 0.03,
  ic_late: 0.01,
  bucket_excess_pct: [0, 0.1, 0.2, 0.3, 0.4],
  spread_pct: 0.4,
  top_excess_early_pct: 0.5,
  top_excess_late_pct: 0.3,
  ...overrides,
});

const curve = (overrides: Partial<StudyCurve> = {}): StudyCurve => ({
  key: "momentum",
  hold_sessions: 5,
  top_n: 20,
  rebalances: 24,
  points: [
    { day: "2024-01-02", equity: 1, benchmark: 1 },
    { day: "2024-03-01", equity: 1.2, benchmark: 1.05 },
    { day: "2024-06-28", equity: 1.5, benchmark: 1.1 },
  ],
  total_return_pct: 50,
  benchmark_return_pct: 10,
  excess_return_pct: 40,
  max_drawdown_pct: -5,
  benchmark_max_drawdown_pct: -8,
  avg_turnover: 0.4,
  cost_paid_pct: 1.2,
  periods: 24,
  period_win_share: 0.6,
  ...overrides,
});

const size = (overrides: Partial<StudySizeRecord> = {}): StudySizeRecord => ({
  key: "momentum",
  top_n: 50,
  horizon: 20,
  dates: 120,
  avg_count: 50,
  excess_pct: 3.9,
  win_share: 0.76,
  excess_early_pct: 1.1,
  excess_late_pct: 2.1,
  ...overrides,
});

const report = (overrides: Partial<ScreenerStudyReport> = {}): ScreenerStudyReport => ({
  id: "study-2024-06-28",
  version: "1",
  as_of: "2024-06-28",
  computed_at: "2024-06-29T02:00:00",
  params,
  universe_names: 800,
  universe_return_pct: { "5": 1.1, "20": 3.4, "60": 8.2 },
  metrics: [],
  presets: [],
  ...overrides,
});

describe("STUDY_HORIZONS", () => {
  it("lists the three horizons the study reports", () => {
    expect(STUDY_HORIZONS).toEqual([5, 20, 60]);
  });
});

describe("presetRecord", () => {
  const source = report({
    presets: [record({ key: "momentum", horizon: 5 }), record({ key: "momentum", horizon: 20 })],
  });

  it("is null without a report or without a selected preset", () => {
    expect(presetRecord(null, "momentum", 20)).toBeNull();
    expect(presetRecord(source, null, 20)).toBeNull();
  });

  it("is null when the preset or the horizon has no record", () => {
    expect(presetRecord(source, "value", 20)).toBeNull();
    expect(presetRecord(source, "momentum", 60)).toBeNull();
  });

  it("returns the record of the selected preset at that horizon", () => {
    expect(presetRecord(source, "momentum", 20)?.horizon).toBe(20);
    expect(presetRecord(source, "momentum", 5)?.horizon).toBe(5);
    expect(presetRecord(source, "momentum", 20)?.excess_pct).toBe(1);
  });
});

describe("presetCurve", () => {
  const source = report({ curves: [curve({ key: "momentum" }), curve({ key: "value" })] });

  it("is null without a report, without a preset, or without curves", () => {
    expect(presetCurve(null, "momentum")).toBeNull();
    expect(presetCurve(source, null)).toBeNull();
    expect(presetCurve(report(), "momentum")).toBeNull();
  });

  it("is null for an unknown preset and returns the matching curve", () => {
    expect(presetCurve(source, "quiet_accumulation")).toBeNull();
    expect(presetCurve(source, "momentum")?.key).toBe("momentum");
    expect(presetCurve(source, "value")?.points).toHaveLength(3);
    expect(presetCurve(source, "value")?.total_return_pct).toBe(50);
  });
});

describe("presetSizes", () => {
  it("is empty without a report, without a preset, or without preset_sizes", () => {
    expect(presetSizes(null, "momentum", 20)).toEqual([]);
    expect(presetSizes(report(), null, 20)).toEqual([]);
    expect(presetSizes(report(), "momentum", 20)).toEqual([]);
  });

  it("keeps only the selected preset and horizon, sorted by top_n", () => {
    const source = report({
      preset_sizes: [
        size({ key: "momentum", top_n: 100, avg_count: 100 }),
        size({ key: "momentum", top_n: 50, avg_count: 50 }),
        size({ key: "value", top_n: 50, avg_count: 50 }),
        size({ key: "momentum", top_n: 50, horizon: 60, avg_count: 50 }),
      ],
    });
    expect(presetSizes(source, "momentum", 20).map((row) => row.top_n)).toEqual([50, 100]);
  });

  it("drops a longer list that is not really longer than the one already shown", () => {
    const thin = report({
      preset_sizes: [size({ top_n: 50, avg_count: 50 }), size({ top_n: 100, avg_count: 55 })],
    });
    expect(presetSizes(thin, "momentum", 20).map((row) => row.top_n)).toEqual([50]);
    const wide = report({
      preset_sizes: [size({ top_n: 50, avg_count: 50 }), size({ top_n: 100, avg_count: 100 })],
    });
    expect(presetSizes(wide, "momentum", 20).map((row) => row.top_n)).toEqual([50, 100]);
  });

  it("drops a top 50 row when the preset only has 21 matches", () => {
    const source = report({ preset_sizes: [size({ top_n: 50, avg_count: 21 })] });
    expect(presetSizes(source, "momentum", 20)).toEqual([]);
  });
});

describe("formatStudyPct", () => {
  it("shows a dash for missing values", () => {
    expect(formatStudyPct(null)).toBe("—");
    expect(formatStudyPct(undefined)).toBe("—");
    expect(formatStudyPct(Number.NaN)).toBe("—");
  });

  it("always signs a real percentage and leaves zero unsigned", () => {
    expect(formatStudyPct(1.23)).toBe("+1.23%");
    expect(formatStudyPct(-0.5)).toBe("-0.50%");
    expect(formatStudyPct(0)).toBe("0.00%");
  });

  it("honours the digit count", () => {
    expect(formatStudyPct(12.3456, 1)).toBe("+12.3%");
    expect(formatStudyPct(-1.235, 3)).toBe("-1.235%");
  });
});

describe("formatShare", () => {
  it("shows a dash for missing values", () => {
    expect(formatShare(null)).toBe("—");
    expect(formatShare(undefined)).toBe("—");
    expect(formatShare(Number.NaN)).toBe("—");
  });

  it("rounds a share to whole percent", () => {
    expect(formatShare(0.664)).toBe("66%");
    expect(formatShare(0.5)).toBe("50%");
    expect(formatShare(0)).toBe("0%");
    expect(formatShare(1)).toBe("100%");
  });
});

describe("formatIc", () => {
  it("shows a dash for missing values", () => {
    expect(formatIc(null)).toBe("—");
    expect(formatIc(undefined)).toBe("—");
    expect(formatIc(Number.NaN)).toBe("—");
  });

  it("is always signed with three decimals", () => {
    expect(formatIc(0.0531)).toBe("+0.053");
    expect(formatIc(-0.0531)).toBe("-0.053");
    expect(formatIc(0)).toBe("+0.000");
  });
});

describe("selectionVerdict", () => {
  it("is good when the excess is positive, the win share is high and both halves agree", () => {
    const row = record({ excess_pct: 1.2, win_share: 0.55, excess_early_pct: 0.4, excess_late_pct: 0.8 });
    expect(selectionVerdict(row)).toBe("good");
  });

  it("is not good when a half is missing or non-positive", () => {
    expect(selectionVerdict(record({ excess_early_pct: null }))).toBe("weak");
    expect(selectionVerdict(record({ excess_late_pct: 0 }))).toBe("weak");
  });

  it("is bad when the excess is negative and the win share is low", () => {
    expect(selectionVerdict(record({ excess_pct: -1, win_share: 0.44 }))).toBe("bad");
  });

  it("checks bad before mixed", () => {
    const row = record({
      excess_pct: -1,
      win_share: 0.4,
      excess_early_pct: 0.5,
      excess_late_pct: -0.5,
    });
    expect(selectionVerdict(row)).toBe("bad");
  });

  it("is mixed when the two halves disagree", () => {
    const row = record({ excess_pct: 0.5, win_share: 0.5, excess_early_pct: 0.3, excess_late_pct: -0.2 });
    expect(selectionVerdict(row)).toBe("mixed");
  });

  it("is weak otherwise", () => {
    expect(selectionVerdict(record({ excess_pct: 0 }))).toBe("weak");
    expect(selectionVerdict(record({ excess_pct: 1, win_share: 0.5 }))).toBe("weak");
    expect(selectionVerdict(record({ excess_pct: -1, win_share: 0.6 }))).toBe("weak");
  });
});

describe("VERDICT_TEXT", () => {
  it("has Traditional Chinese copy for every verdict", () => {
    expect(Object.keys(VERDICT_TEXT)).toEqual(["good", "mixed", "weak", "bad"]);
    expect(VERDICT_TEXT.good).toBe("過去表現穩定優於平均");
    expect(VERDICT_TEXT.mixed).toBe("前後期表現不一致");
    expect(VERDICT_TEXT.weak).toBe("優勢不明顯");
    expect(VERDICT_TEXT.bad).toBe("過去表現落後平均");
  });
});

describe("verdictTone", () => {
  it("maps each verdict to a tone class suffix", () => {
    expect(verdictTone("good")).toBe("up");
    expect(verdictTone("bad")).toBe("down");
    expect(verdictTone("mixed")).toBe("warn");
    expect(verdictTone("weak")).toBe("flat");
  });
});

describe("icInconsistent", () => {
  it("is true when early and late IC have opposite signs", () => {
    expect(icInconsistent(metric({ ic_early: 0.04, ic_late: -0.01 }))).toBe(true);
    expect(icInconsistent(metric({ ic_early: -0.04, ic_late: 0.01 }))).toBe(true);
  });

  it("is false when they agree, when either is missing, or when either is zero", () => {
    expect(icInconsistent(metric({ ic_early: 0.04, ic_late: 0.01 }))).toBe(false);
    expect(icInconsistent(metric({ ic_early: null, ic_late: -0.01 }))).toBe(false);
    expect(icInconsistent(metric({ ic_early: 0.04, ic_late: null }))).toBe(false);
    expect(icInconsistent(metric({ ic_early: 0, ic_late: -0.01 }))).toBe(false);
    expect(icInconsistent(metric({ ic_early: 0.04, ic_late: 0 }))).toBe(false);
  });
});

describe("studyRows", () => {
  it("is empty when the report is missing", () => {
    expect(studyRows(null, 20, "t")).toEqual([]);
  });

  it("keeps only the requested horizon", () => {
    const source = report({
      metrics: [metric({ horizon: 5 }), metric({ horizon: 20 }), metric({ horizon: 60 })],
    });
    const rows = studyRows(source, 20, "ic");
    expect(rows).toHaveLength(1);
    expect(rows[0].horizon).toBe(20);
  });

  it("sorts by |ic_t| descending and puts null last", () => {
    const source = report({
      metrics: [
        metric({ key: "a", ic_t: 1 }),
        metric({ key: "b", ic_t: null }),
        metric({ key: "c", ic_t: -3 }),
        metric({ key: "d", ic_t: 2 }),
      ],
    });
    expect(studyRows(source, 20, "t").map((row) => row.key)).toEqual(["c", "d", "a", "b"]);
  });

  it("puts a metric measured on too few sample dates after the others", () => {
    const source = report({
      metrics: [
        metric({ key: "few", ic_t: 9, dates: THIN_SAMPLE_DATES - 1 }),
        metric({ key: "weak", ic_t: 0.5, dates: THIN_SAMPLE_DATES }),
        metric({ key: "strong", ic_t: 2, dates: 60 }),
      ],
    });
    expect(studyRows(source, 20, "t").map((row) => row.key)).toEqual(["strong", "weak", "few"]);
    expect(source.metrics.map(thinSample)).toEqual([true, false, false]);
  });

  it("sorts by ic_mean, spread_pct and ic_positive_share", () => {
    const source = report({
      metrics: [
        metric({ key: "low", ic_mean: 0.01, spread_pct: 5, ic_positive_share: 0.9 }),
        metric({ key: "high", ic_mean: 0.05, spread_pct: 1, ic_positive_share: 0.2 }),
        metric({ key: "mid", ic_mean: 0.03, spread_pct: 9, ic_positive_share: 0.5 }),
      ],
    });
    expect(studyRows(source, 20, "ic").map((row) => row.key)).toEqual(["high", "mid", "low"]);
    expect(studyRows(source, 20, "spread").map((row) => row.key)).toEqual(["mid", "low", "high"]);
    expect(studyRows(source, 20, "positive").map((row) => row.key)).toEqual(["low", "mid", "high"]);
  });

  it("keeps the report order on ties", () => {
    const source = report({
      metrics: [
        metric({ key: "first", ic_t: 2 }),
        metric({ key: "second", ic_t: 2 }),
        metric({ key: "third", ic_t: 1 }),
      ],
    });
    expect(studyRows(source, 20, "t").map((row) => row.key)).toEqual(["first", "second", "third"]);
  });

  it("does not mutate the report", () => {
    const source = report({
      metrics: [metric({ key: "a", ic_t: 1 }), metric({ key: "b", ic_t: 9 })],
    });
    const before = source.metrics.map((row) => row.key);
    studyRows(source, 20, "t");
    expect(source.metrics.map((row) => row.key)).toEqual(before);
  });
});

describe("bucketBars", () => {
  it("returns flat bars when every value is zero", () => {
    expect(bucketBars([0, 0, 0, 0, 0])).toEqual([
      { height: 0, positive: true },
      { height: 0, positive: true },
      { height: 0, positive: true },
      { height: 0, positive: true },
      { height: 0, positive: true },
    ]);
  });

  it("scales each bar by the largest absolute value", () => {
    expect(bucketBars([-2, 0, 1])).toEqual([
      { height: 1, positive: false },
      { height: 0, positive: true },
      { height: 0.5, positive: true },
    ]);
  });

  it("has no bars for an empty list", () => {
    expect(bucketBars([])).toEqual([]);
  });
});

describe("curveGeometry", () => {
  /** y values of an SVG path, in order. */
  const ysOf = (path: string): number[] =>
    path
      .split(" ")
      .filter((token) => token !== "M" && token !== "L")
      .filter((_, index) => index % 2 === 1)
      .map(Number);

  const points = (values: number[]): StudyCurvePoint[] =>
    values.map((value, index) => ({
      day: `2024-01-${String(index + 1).padStart(2, "0")}`,
      equity: value,
      benchmark: 1,
    }));

  it("is null for fewer than two points", () => {
    expect(curveGeometry([])).toBeNull();
    expect(curveGeometry([{ day: "2024-01-02", equity: 1, benchmark: 1 }])).toBeNull();
  });

  it("spreads x evenly from pad to width - pad", () => {
    const g = curveGeometry(points([1, 1.5, 2]), 640, 180, 8);
    expect(g?.width).toBe(640);
    expect(g?.height).toBe(180);
    expect(g?.equity.startsWith("M 8.0 ")).toBe(true);
    expect(g?.equity).toContain("L 632.0 ");
    expect(g?.benchmark.startsWith("M 8.0 ")).toBe(true);
  });

  it("draws a rising series higher on screen than it starts", () => {
    const g = curveGeometry(points([1, 1.2, 1.6]));
    const ys = ysOf(g?.equity ?? "");
    expect(ys).toHaveLength(3);
    expect(ys[0]).toBeGreaterThan(ys[1]);
    expect(ys[1]).toBeGreaterThan(ys[2]);
  });

  it("keeps the baseline inside the box and spans both series", () => {
    const g = curveGeometry(points([0.8, 1.4]));
    expect(g?.min).toBe(0.8);
    expect(g?.max).toBe(1.4);
    expect(g?.baseline).toBeGreaterThan(8);
    expect(g?.baseline).toBeLessThan(172);
    expect(curveGeometry(points([0.8, 0.9]))?.max).toBe(1);
  });

  it("puts a flat series at mid-height", () => {
    const g = curveGeometry(points([1, 1, 1]));
    expect(g?.min).toBe(1);
    expect(g?.max).toBe(1);
    expect(g?.baseline).toBe(90);
    expect(ysOf(g?.equity ?? "")).toEqual([90, 90, 90]);
    expect(ysOf(g?.benchmark ?? "")).toEqual([90, 90, 90]);
  });
});
