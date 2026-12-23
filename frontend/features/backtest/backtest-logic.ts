/** Pure parts of the single-stock backtest: the date presets and the job polling. */
import type { BacktestJob } from "@/lib/api/types";

export type BacktestPeriod = "1y" | "3y" | "all" | "custom";

export const PERIOD_OPTIONS: { value: BacktestPeriod; label: string }[] = [
  { value: "1y", label: "近 1 年" },
  { value: "3y", label: "近 3 年" },
  { value: "all", label: "全部" },
];

/** Sent for 全部: earlier than any stored daily bar, so the engine starts at the first one. */
export const ALL_HISTORY_START = "1990-01-01";

const PERIOD_YEARS = { "1y": 1, "3y": 3 } as const;

/** The start date a period stands for, counted back from the data cut-off date. */
export function periodStart(period: BacktestPeriod, customStart: string, asOf: string): string {
  if (period === "custom") return customStart;
  if (period === "all") return ALL_HISTORY_START;
  const [year, month, day] = asOf.split("-");
  const monthDay = month === "02" && day === "29" ? "02-28" : `${month}-${day}`;
  return `${Number(year) - PERIOD_YEARS[period]}-${monthDay}`;
}

/** The last falling year of the market: a test that starts after it began only saw a rising one. */
const BEAR_START = "2022-01-31";
/** A start this much later than asked is a gap in the data, not a holiday. */
const START_SLACK_DAYS = 14;

/**
 * Says when the test really starts well after the requested date, because the stored daily bars
 * of this stock (or the 60 sessions the first score needs) do not go back that far.
 */
export function coverageNotice(requested: string | undefined, first: string | undefined): string | null {
  if (!requested || !first) return null;
  if (requested === ALL_HISTORY_START) {
    return first > BEAR_START
      ? `站內這檔的日線只夠從 ${first} 開始算，沒有完整涵蓋 2022 年的空頭，成績可能只反映上漲期間。`
      : null;
  }
  const late = (Date.parse(first) - Date.parse(requested)) / 86_400_000;
  return late > START_SLACK_DAYS
    ? `站內這檔的日線不足所選期間：選的是 ${requested} 起，實際只從 ${first} 開始算。`
    : null;
}

/** Once a second while a job is young, then every three seconds; about three minutes in all. */
export const POLL_DELAYS_MS: readonly number[] = [
  ...Array<number>(30).fill(1_000),
  ...Array<number>(50).fill(3_000),
];

/** A dropped request is retried this many times in a row before polling gives up. */
const MAX_POLL_ERRORS = 3;

/**
 * Follow a job until it finishes or the delays run out. Returns the last job read: still
 * queued or running means the caller keeps it and may ask again later.
 */
export async function pollBacktest({
  read,
  wait,
  onJob,
  delays = POLL_DELAYS_MS,
}: {
  read: () => Promise<BacktestJob>;
  wait: (ms: number) => Promise<void>;
  onJob: (job: BacktestJob) => void;
  delays?: readonly number[];
}): Promise<BacktestJob> {
  let errors = 0;
  for (let attempt = 0; ; attempt += 1) {
    try {
      const job = await read();
      errors = 0;
      onJob(job);
      if (job.status === "completed" || job.status === "failed" || attempt >= delays.length) return job;
    } catch (error) {
      errors += 1;
      const aborted = error instanceof Error && error.name === "AbortError";
      if (aborted || errors >= MAX_POLL_ERRORS || attempt >= delays.length) throw error;
    }
    await wait(delays[attempt] ?? 0);
  }
}
