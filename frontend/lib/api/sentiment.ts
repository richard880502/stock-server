/**
 * 輿論 (public opinion): media (news) and crowd (PTT 股板, aggregates only) layers.
 * Types are tolerant on purpose: every field may be null, and absent when this frontend is
 * newer than the API (test `== null`). Routes answer HTTP 404 on an older API; that is
 * "not available" (the layer is hidden quietly), distinct from a failure (shown with a retry).
 */
import { apiUrl, fetchJson } from "./client";
import { ApiError } from "./errors";

type Init = RequestInit;

export type AttentionLevel = "high" | "normal" | "low" | "unknown";

export type Attention = {
  z?: number | null;
  baseline_mean?: number | null;
  baseline_days?: number | null;
  level?: AttentionLevel | string | null;
  /** Crowd layer only: z >= 3 and posts >= 5. */
  sudden?: boolean | null;
  /** Which covered days the baseline used: the same kind as the window, or all of them. */
  baseline_kind?: "trading" | "non_trading" | "all" | string | null;
};

/**
 * The current window of a `today` block: always 24 hours — the trailing 24 hours up to now
 * when `as_of` is today (Taipei), else that calendar day. Absent on older APIs.
 */
export type WindowInfo = {
  window_hours?: number | null;
  window_start?: string | null;
};

export type MediaLabel = "bullish" | "neutral" | "bearish";

export type MediaHeadline = {
  id?: string | null;
  title?: string | null;
  /** `rss:example.com` or similar. */
  source?: string | null;
  published_at?: string | null;
  label?: MediaLabel | string | null;
  url?: string | null;
};

export type MediaCounts = {
  count?: number | null;
  sources?: number | null;
  bullish?: number | null;
  neutral?: number | null;
  bearish?: number | null;
  unclassified?: number | null;
};

export type StockMedia = {
  symbol?: string | null;
  as_of?: string | null;
  data_through?: string | null;
  today?: (MediaCounts & WindowInfo) | null;
  window?: (MediaCounts & { days?: number | null }) | null;
  attention?: Attention | null;
  tone?: { balance?: number | null; label?: string | null; sample?: number | null } | null;
  headlines?: MediaHeadline[] | null;
  history?: { date?: string | null; count?: number | null; bullish?: number | null; neutral?: number | null; bearish?: number | null }[] | null;
  coverage?: "feeds" | "search" | "none" | string | null;
  notice?: string | null;
};

export type StockCrowd = {
  symbol?: string | null;
  as_of?: string | null;
  data_through?: string | null;
  source?: string | null;
  today?: ({ posts?: number | null; pushes?: number | null; boos?: number | null; comments?: number | null } & WindowInfo) | null;
  window?: { days?: number | null; posts?: number | null; pushes?: number | null; boos?: number | null } | null;
  attention?: Attention | null;
  mood?: { push_ratio?: number | null; label?: string | null; sample?: number | null } | null;
  categories?: Record<string, number | null> | null;
  history?: { date?: string | null; posts?: number | null; pushes?: number | null; boos?: number | null }[] | null;
  notice?: string | null;
};

export type MarketMediaRow = {
  symbol: string;
  name?: string | null;
  count?: number | null;
  sources?: number | null;
  z?: number | null;
  balance?: number | null;
  label?: string | null;
  sample?: number | null;
  /** Sent by the server; older APIs omit it and the UI falls back to the z-score. */
  level?: string | null;
};

export type MarketMedia = WindowInfo & {
  as_of?: string | null;
  data_through?: string | null;
  most_covered?: MarketMediaRow[] | null;
  most_bullish?: MarketMediaRow[] | null;
  most_bearish?: MarketMediaRow[] | null;
  feeds?:
    | {
        source?: string | null;
        last_fetched_at?: string | null;
        items_24h?: number | null;
        ok?: boolean | null;
        error_streak?: number | null;
        retry_after?: string | null;
      }[]
    | null;
  notice?: string | null;
};

export type MarketCrowdRow = {
  symbol: string;
  name?: string | null;
  posts?: number | null;
  z?: number | null;
  push_ratio?: number | null;
  sudden?: boolean | null;
  level?: string | null;
  sample?: number | null;
};

export type MarketCrowd = WindowInfo & {
  as_of?: string | null;
  data_through?: string | null;
  source?: string | null;
  most_discussed?: MarketCrowdRow[] | null;
  sudden?: MarketCrowdRow[] | null;
  status?: { last_fetched_at?: string | null; ok?: boolean | null; blocked_until?: string | null } | null;
  notice?: string | null;
};

/** A layer's answer: the data, or "the API does not have this route (yet)". */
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

const stockPath = (symbol: string, layer: string) => `/api/v1/stocks/${encodeURIComponent(symbol)}/${layer}`;

export const getStockMedia = (symbol: string, asOf?: string | null, days?: number | null, init?: Init) =>
  fetchMaybe<StockMedia>(`${stockPath(symbol, "media")}${query({ as_of: asOf, days })}`, init);

export const getStockCrowd = (symbol: string, asOf?: string | null, days?: number | null, init?: Init) =>
  fetchMaybe<StockCrowd>(`${stockPath(symbol, "crowd")}${query({ as_of: asOf, days })}`, init);

export const getMarketMedia = (asOf?: string | null, limit?: number | null, init?: Init) =>
  fetchMaybe<MarketMedia>(`/api/v1/market/media${query({ as_of: asOf, limit })}`, init);

export const getMarketCrowd = (asOf?: string | null, limit?: number | null, init?: Init) =>
  fetchMaybe<MarketCrowd>(`/api/v1/market/crowd${query({ as_of: asOf, limit })}`, init);
