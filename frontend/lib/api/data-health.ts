// Data health (資料健康狀態): what each collected dataset received on each day, the current
// problems, and the per-source request records. The JSON mirrors
// src/quant_signal/domain/data_health.py. Dates are ISO strings (Taipei calendar days).
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type CellStatus = "complete" | "partial" | "missing" | "not_expected" | "pending" | "disabled";
export type HealthLevel = "ok" | "watch" | "alert";

export type DayCell = { day: string; status: CellStatus; count: number };

export type DatasetHealth = {
  key: string;
  name: string;
  group: string;
  origin: string;
  cadence: "daily" | "every_day" | "weekly" | "monthly" | "quarterly";
  cadence_note: string;
  level: HealthLevel;
  latest_date: string | null;
  /** How far behind, in `lag_unit` (0 = up to date): expected sessions for daily data, periods
   * whose deadline passed without data for weekly / monthly / quarterly data. */
  age_sessions: number | null;
  lag_unit: "session" | "period";
  /** Periodic data: label of the newest stored period ("2026-10", "2026Q3"). */
  latest_period: string | null;
  /** The collector is switched off: nothing is expected or judged. */
  disabled: boolean;
  missing_run: number;
  missing_since: string | null;
  latest_count: number | null;
  normal_count: number | null;
  note: string | null;
  days: DayCell[];
};

export type HealthProblem = {
  key: string;
  name: string;
  level: HealthLevel;
  since: string | null;
  missed: number;
  message: string;
};

export type SourceDay = {
  day: string;
  /** null: not recorded anywhere for that day. */
  requests: number | null;
  blocked: number | null;
  errors: number | null;
  records: number | null;
};

export type SourceHealth = {
  key: string;
  name: string;
  /** "requests": real request counts; "records": only the outcomes the collectors store. */
  mode: "requests" | "records";
  cap: number | null;
  cap_note: string | null;
  blocked_now: boolean;
  blocked_until: string | null;
  note: string | null;
  days: SourceDay[];
};

export type HealthReport = {
  as_of: string;
  days: string[];
  overall: HealthLevel;
  overall_label: string;
  summary: string;
  problems: HealthProblem[];
  datasets: DatasetHealth[];
  sources: SourceHealth[];
  /** Days of the window inferred to be unscheduled market closures. */
  inferred_closures: string[];
};

export type HealthStatus = {
  as_of: string;
  overall: HealthLevel;
  overall_label: string;
  summary: string;
  problem_count: number;
  problems: HealthProblem[];
};

const base = "/api/v1/data-health";

export const getDataHealth = (days = 30, init?: Init) =>
  fetchJson<HealthReport>(apiUrl(`${base}?days=${days}`), init);

export const getDataHealthStatus = (init?: Init) =>
  fetchJson<HealthStatus>(apiUrl(`${base}/status`), init);
