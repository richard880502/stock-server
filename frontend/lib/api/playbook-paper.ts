/**
 * 規則追蹤帳戶: GET /api/v1/playbook/paper. Kept apart from playbook.ts, whose types mirror
 * domain/playbook.py name for name. Money is integer NT$, percentages are percent.
 */
import { apiUrl, fetchJson } from "./client";
import type { FollowMode } from "./paper";

type Init = Pick<RequestInit, "signal">;

export type PlaybookPaperAccount = {
  id: string;
  name: string;
  mode: FollowMode;
  label: string;
  started_at: string;
  equity: number;
  cash: number;
  cash_pct: number;
  total_return_pct: number;
  /** TAIEX since the account started; null when unknown. */
  benchmark_return_pct: number | null;
  positions: number;
  working_orders: number;
  last_fill_at: string | null;
  buys_filled: number;
  sells_filled: number;
  /** Skipped signals: reason code -> count. */
  skipped: Record<string, number>;
};

export type PlaybookPaper = {
  enabled: boolean;
  slot_pct: number;
  initial_cash: number;
  accounts: PlaybookPaperAccount[];
  notes: string[];
};

export const getPlaybookPaper = (init?: Init) => fetchJson<PlaybookPaper>(apiUrl("/api/v1/playbook/paper"), init);
