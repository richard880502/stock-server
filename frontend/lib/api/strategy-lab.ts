// Strategy lab (策略實驗室) API: /api/v1/strategy-lab/*. Types live in strategy-lab-types.ts.
import { apiUrl, fetchJson, postJson } from "./client";
import type { LabMeta, StrategyRun, StrategyRunList } from "./strategy-lab-types";

type Init = Pick<RequestInit, "signal">;

const base = "/api/v1/strategy-lab";

export const getLabMeta = (init?: Init) => fetchJson<LabMeta>(apiUrl(`${base}/meta`), init);

/**
 * The AI writes the rules: this call waits for it and can take up to about a minute. Answers a
 * rejected or queued run, or an already finished one when the same rules were tested before.
 */
export const proposeStrategy = (goal: string, init?: Init) =>
  postJson<StrategyRun>(apiUrl(`${base}/proposals`), { goal }, init);

export function listRuns(query: { limit: number; offset: number }, init?: Init): Promise<StrategyRunList> {
  const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
  return fetchJson<StrategyRunList>(apiUrl(`${base}/runs?${params}`), init);
}

export const getRun = (id: string, init?: Init) =>
  fetchJson<StrategyRun>(apiUrl(`${base}/runs/${encodeURIComponent(id)}`), init);
