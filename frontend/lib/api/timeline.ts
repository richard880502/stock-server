// 公告與報導時間軸: official announcements and media reports on one time line.
// The JSON mirrors src/quant_signal/domain/timeline.py. Returns are percentages (1.5 = 1.5%);
// `lead_hours` is positive when the first linked media report is dated before the announcement
// (a timestamp comparison only, not evidence of who knew what).
// A 404 means an older API without the route: "not available", distinct from a failure.
import { apiUrl, fetchJson } from "./client";
import { ApiError } from "./errors";

type Init = Pick<RequestInit, "signal">;

// clarification: the announcement answers a press report; same_day: only a date, the announcement's own date.
export type TimelineLabel = "media_first" | "official_first" | "simultaneous" | "clarification" | "same_day";
export type GroupKind = "linked" | "official_only" | "media_only";
export type TimelineScope = "all" | "official";

export type TimelineEntry = {
  key: string;
  kind: "official" | "media";
  /** The time used (UTC). */
  at: string;
  /** announced: the exchange's own time; published: the publisher's; first_seen: when we first held it. */
  time_basis: "announced" | "published" | "first_seen";
  first_seen_at: string;
  /** The trading session the item falls into (YYYY-MM-DD). */
  session: string;
  title: string;
  source: string;
  url: string | null;
  event_kind: "material" | "ex_rights" | null;
  category: string | null;
  polarity: "positive" | "negative" | "neutral" | null;
  date_only: boolean;
  /** The time is unreliable (a date only, or a publisher time far before we first held the row). */
  approximate: boolean;
};

export type PriceWindow = {
  stock_pct: number | null;
  market_pct: number | null;
  excess_pct: number | null;
  sessions: number;
  expected: number;
};

export type GroupPrice = {
  session: string;
  /** No stock traded that session although later sessions exist (休市). */
  closed: boolean;
  session_return_pct: number | null;
  market_session_pct: number | null;
  before: PriceWindow;
  after: PriceWindow;
};

export type TimelineGroup = {
  id: string;
  kind: GroupKind;
  official: TimelineEntry | null;
  media: TimelineEntry[];
  first_at: string;
  session: string;
  label: TimelineLabel | null;
  label_text: string | null;
  lead_hours: number | null;
  approximate: boolean;
  price: GroupPrice | null;
};

export type TimelineSummary = {
  official_events: number;
  with_media: number;
  media_first: number;
  official_first: number;
  simultaneous: number;
  clarification: number;
  same_day: number;
  approximate: number;
  median_lead_hours: number | null;
  media_items: number;
  unlinked_media: number;
};

export type StockTimeline = {
  symbol: string;
  name: string | null;
  as_of: string;
  days: number;
  window_start: string;
  data_through: string | null;
  summary: TimelineSummary;
  scope: TimelineScope;
  total_groups: number;
  groups: TimelineGroup[];
  crowd: { date: string; posts: number }[];
  notes: string[];
};

export type MediaFirstRow = {
  symbol: string;
  name: string | null;
  official: TimelineEntry;
  first_media: TimelineEntry;
  media_count: number;
  lead_hours: number;
  pre_move: PriceWindow | null;
};

export type MediaFirstList = {
  as_of: string;
  days: number;
  min_lead_hours: number;
  total: number;
  offset: number;
  limit: number;
  rows: MediaFirstRow[];
  notes: string[];
};

/** The answer of a route that an older API may not have. */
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

export const getStockTimeline = (
  symbol: string,
  options: { asOf?: string | null; days?: number; limit?: number; scope?: TimelineScope } = {},
  init?: Init,
) =>
  fetchMaybe<StockTimeline>(
    `/api/v1/stocks/${encodeURIComponent(symbol)}/timeline${query({
      as_of: options.asOf,
      days: options.days,
      limit: options.limit,
      scope: options.scope,
    })}`,
    init,
  );

export const getMediaFirstList = (
  options: { asOf?: string | null; days?: number; minHours?: number; limit?: number; offset?: number } = {},
  init?: Init,
) =>
  fetchMaybe<MediaFirstList>(
    `/api/v1/market/timeline/media-first${query({
      as_of: options.asOf,
      days: options.days,
      min_hours: options.minHours,
      limit: options.limit,
      offset: options.offset,
    })}`,
    init,
  );
