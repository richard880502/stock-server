"use client";

import { usePolled } from "@/features/paper/use-paper-data";
import { getStockTimeline, type Maybe, type StockTimeline, type TimelineScope } from "@/lib/api/timeline";

export const TIMELINE_DAYS = 60;
export const FIRST_PAGE = 40;
export const MAX_PAGE = 200;

/** One stock's timeline for a scope and a page size; the key changes (and the view reloads) with any of them. */
export function useStockTimeline(symbol: string, asOf: string | null, scope: TimelineScope, limit: number) {
  const key = `timeline|${symbol}|${asOf ?? ""}|${scope}|${limit}`;
  return usePolled<Maybe<StockTimeline>>(key, (signal) =>
    getStockTimeline(symbol, { asOf, days: TIMELINE_DAYS, limit, scope }, { signal }),
  );
}
