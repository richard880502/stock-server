/**
 * 主管機關公告 (regulator notices): the Financial Supervisory Commission's own RSS items,
 * for display and counting only. The JSON mirrors src/quant_signal/domain/regulator.py.
 * Routes answer HTTP 404 on an older API; that is "not available" (the block is hidden quietly),
 * distinct from a failure (shown with a retry).
 */
import { apiUrl, fetchJson } from "./client";
import { ApiError } from "./errors";

type Init = Pick<RequestInit, "signal">;

export type RegulatorKind = "press" | "announcement" | "penalty" | "interpretation";

export type RegulatorNotice = {
  /** `<kind>:<the feed's own record id>`, stable across refetches. */
  id: string;
  kind: RegulatorKind | string;
  kind_label?: string | null;
  title: string;
  url: string;
  /** The calendar date the FSC gave (the feed has no time of day). */
  published_on: string;
  first_seen_at?: string | null;
  /** Listed companies a penalty's title names; empty for every other notice. */
  symbols?: string[] | null;
};

export type RegulatorNoticePage = {
  as_of: string;
  total: number;
  limit: number;
  offset: number;
  items: RegulatorNotice[];
  data_through?: string | null;
  /** The first day this system held any notice; earlier days are not covered. */
  coverage_from?: string | null;
  notice?: string | null;
};

export type RegulatorDay = {
  date: string;
  press: number;
  announcement: number;
  penalty: number;
  interpretation: number;
  total: number;
};

export type RegulatorDailyCounts = {
  as_of: string;
  start: string;
  end: string;
  days: RegulatorDay[];
  totals: Partial<Record<RegulatorKind, number>>;
  data_through?: string | null;
  coverage_from?: string | null;
  notice?: string | null;
};

/** A block's answer: the data, or "the API does not have this route (yet)". */
export type Maybe<T> = { available: true; data: T } | { available: false };

async function fetchMaybe<T>(path: string, init?: Init): Promise<Maybe<T>> {
  try {
    return { available: true, data: await fetchJson<T>(apiUrl(path), init) };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return { available: false };
    throw error;
  }
}

function query(params: Record<string, string | number | null | undefined>): string {
  const parts = Object.entries(params)
    .filter(([, value]) => value != null && value !== "")
    .map(([key, value]) => `${key}=${encodeURIComponent(String(value))}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

export type NoticeQuery = {
  kind?: RegulatorKind | null;
  symbol?: string | null;
  start?: string | null;
  end?: string | null;
  asOf?: string | null;
  limit?: number | null;
  offset?: number | null;
};

export const getRegulatorNotices = (params: NoticeQuery = {}, init?: Init) =>
  fetchMaybe<RegulatorNoticePage>(
    `/api/v1/regulator/notices${query({
      kind: params.kind,
      symbol: params.symbol,
      start: params.start,
      end: params.end,
      as_of: params.asOf,
      limit: params.limit,
      offset: params.offset,
    })}`,
    init,
  );

export const getRegulatorDaily = (params: Pick<NoticeQuery, "kind" | "start" | "end" | "asOf"> = {}, init?: Init) =>
  fetchMaybe<RegulatorDailyCounts>(
    `/api/v1/regulator/notices/daily${query({ kind: params.kind, start: params.start, end: params.end, as_of: params.asOf })}`,
    init,
  );
