// Pure helpers for the screener factor study (因子成效) panel: no React, no fetching.
import type {
  ScreenerStudyReport,
  StudyCurve,
  StudyCurvePoint,
  StudyMetricRecord,
  StudySelectionRecord,
  StudySizeRecord,
} from "@/lib/api/types";

export const STUDY_HORIZONS = [5, 20, 60] as const;

const MISSING = "—";

/** The preset's record at one horizon, or null. */
export function presetRecord(
  report: ScreenerStudyReport | null,
  preset: string | null,
  horizon: number,
): StudySelectionRecord | null {
  if (!report || !preset) return null;
  return report.presets.find((row) => row.key === preset && row.horizon === horizon) ?? null;
}

/** The preset's record at longer list sizes (top 50, top 100), sorted by top_n. */
export function presetSizes(
  report: ScreenerStudyReport | null,
  presetKey: string | null,
  horizon: number,
): StudySizeRecord[] {
  if (!report || !presetKey || !report.preset_sizes) return [];
  let shown = report.params.top_n;
  const kept: StudySizeRecord[] = [];
  const rows = report.preset_sizes
    .filter((row) => row.key === presetKey && row.horizon === horizon)
    .sort((a, b) => a.top_n - b.top_n);
  for (const row of rows) {
    if (row.avg_count < shown * 1.2) continue;
    kept.push(row);
    shown = row.avg_count;
  }
  return kept;
}

/** The preset's equity curve, or null (older reports have none). */
export function presetCurve(
  report: ScreenerStudyReport | null,
  preset: string | null,
): StudyCurve | null {
  if (!report || !preset) return null;
  return report.curves?.find((curve) => curve.key === preset) ?? null;
}

/** +1.23 -> "+1.23%", -0.5 -> "-0.50%", null/undefined/NaN -> "—". */
export function formatStudyPct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return MISSING;
  if (value > 0) return `+${value.toFixed(digits)}%`;
  if (value < 0) return `-${Math.abs(value).toFixed(digits)}%`;
  return `${(0).toFixed(digits)}%`;
}

/** 0.664 -> "66%"; null/undefined/NaN -> "—". */
export function formatShare(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return MISSING;
  return `${(value * 100).toFixed(0)}%`;
}

/** 0.0531 -> "+0.053"; null -> "—" (3 decimals, always signed). */
export function formatIc(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return MISSING;
  return `${value < 0 ? "-" : "+"}${Math.abs(value).toFixed(3)}`;
}

export type RecordVerdict = "good" | "mixed" | "weak" | "bad";

/** -1, 0 or +1; missing values and 0 have no sign. */
const signOf = (value: number | null | undefined): number => {
  if (value === null || value === undefined || Number.isNaN(value) || value === 0) return 0;
  return value > 0 ? 1 : -1;
};

/**
 * A plain reading of one selection record:
 * - "good": excess_pct > 0, win_share >= 0.55, and both excess_early_pct and excess_late_pct > 0
 * - "bad": excess_pct < 0 and win_share < 0.45
 * - "mixed": excess_early_pct and excess_late_pct are both non-null and have opposite signs
 *   (checked after "good" and "bad")
 * - "weak": everything else
 */
export function selectionVerdict(record: StudySelectionRecord): RecordVerdict {
  const { excess_pct: excess, win_share: win, excess_early_pct: early, excess_late_pct: late } = record;
  if (excess > 0 && win >= 0.55 && signOf(early) === 1 && signOf(late) === 1) return "good";
  if (excess < 0 && win < 0.45) return "bad";
  if (signOf(early) !== 0 && signOf(early) === -signOf(late)) return "mixed";
  return "weak";
}

export const VERDICT_TEXT: Record<RecordVerdict, string> = {
  good: "過去表現穩定優於平均",
  mixed: "前後期表現不一致",
  weak: "優勢不明顯",
  bad: "過去表現落後平均",
};

/** Tone class suffix used with `tone-…`: good -> "up", bad -> "down", mixed -> "warn", weak -> "flat". */
export function verdictTone(verdict: RecordVerdict): "up" | "down" | "warn" | "flat" {
  if (verdict === "good") return "up";
  if (verdict === "bad") return "down";
  if (verdict === "mixed") return "warn";
  return "flat";
}

/** True when early and late IC are both non-null and have opposite signs (0 counts as no sign: false). */
export function icInconsistent(record: StudyMetricRecord): boolean {
  const early = signOf(record.ic_early);
  return early !== 0 && early === -signOf(record.ic_late);
}

export type StudySort = "t" | "ic" | "spread" | "positive";

/** Fewer sample dates than this is too thin to rank a metric on (about five months). */
export const THIN_SAMPLE_DATES = 20;

/** A metric measured on so few sample dates that its figures are mostly noise. */
export function thinSample(record: StudyMetricRecord): boolean {
  return record.dates < THIN_SAMPLE_DATES;
}

/**
 * Rows of one horizon, sorted descending by: "t" -> |ic_t| (null last), "ic" -> ic_mean,
 * "spread" -> spread_pct, "positive" -> ic_positive_share. Ties keep the report order.
 * Thin samples go after all the others under every sort: a handful of dates gives the
 * largest figures by chance. Does not mutate the report.
 */
export function studyRows(
  report: ScreenerStudyReport | null,
  horizon: number,
  sort: StudySort,
): StudyMetricRecord[] {
  if (!report) return [];
  const rows = report.metrics.filter((row) => row.horizon === horizon);
  const value = (row: StudyMetricRecord): number | null => {
    if (sort === "t") return row.ic_t === null ? null : Math.abs(row.ic_t);
    if (sort === "ic") return row.ic_mean;
    if (sort === "spread") return row.spread_pct;
    return row.ic_positive_share;
  };
  return rows.sort((a, b) => {
    if (thinSample(a) !== thinSample(b)) return thinSample(a) ? 1 : -1;
    const left = value(a);
    const right = value(b);
    if (left === null) return right === null ? 0 : 1;
    if (right === null) return -1;
    return right - left;
  });
}

/**
 * Bar geometry for the five-bucket mini chart: for each bucket value, `height` 0..1
 * (|value| / max |value| over the buckets, 0 when the max is 0) and `positive` (value >= 0).
 */
export function bucketBars(values: number[]): { height: number; positive: boolean }[] {
  const peak = values.reduce((largest, value) => Math.max(largest, Math.abs(value)), 0);
  return values.map((value) => ({
    height: peak === 0 ? 0 : Math.abs(value) / peak,
    positive: value >= 0,
  }));
}

export type CurveGeometry = {
  width: number;
  height: number;
  /** SVG path data ("M x y L x y …") for each series, 1 decimal. */
  equity: string;
  benchmark: string;
  /** y of the 1.0 starting level. */
  baseline: number;
  min: number;
  max: number;
};

/**
 * Line geometry for the two series in a `width` x `height` box with `pad` pixels of inner
 * padding on every side. x is spread evenly over the points (first at pad, last at
 * width - pad); y maps [min, max] of both series (always including 1.0) to
 * [height - pad, pad]. Returns null for fewer than 2 points. When min === max the lines sit
 * at mid-height.
 */
export function curveGeometry(
  points: StudyCurvePoint[],
  width = 640,
  height = 180,
  pad = 8,
): CurveGeometry | null {
  if (points.length < 2) return null;
  let min = 1;
  let max = 1;
  for (const point of points) {
    min = Math.min(min, point.equity, point.benchmark);
    max = Math.max(max, point.equity, point.benchmark);
  }
  const flat = min === max;
  const xAt = (index: number): number => pad + ((width - pad * 2) * index) / (points.length - 1);
  const yAt = (value: number): number =>
    flat ? height / 2 : height - pad - ((value - min) / (max - min)) * (height - pad * 2);
  const pathOf = (pick: (point: StudyCurvePoint) => number): string =>
    points
      .map((point, index) => `${index === 0 ? "M" : "L"} ${xAt(index).toFixed(1)} ${yAt(pick(point)).toFixed(1)}`)
      .join(" ");
  return {
    width,
    height,
    equity: pathOf((point) => point.equity),
    benchmark: pathOf((point) => point.benchmark),
    baseline: yAt(1),
    min,
    max,
  };
}
