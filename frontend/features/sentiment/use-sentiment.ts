"use client";

import { usePolled } from "@/features/paper/use-paper-data";
import { getMarketCrowd, getMarketMedia, getStockCrowd, getStockMedia, type Maybe, type MarketCrowd, type MarketMedia, type StockCrowd, type StockMedia } from "@/lib/api/sentiment";
import type { LayerView } from "./sentiment-model";

export type Layer<T> = { view: LayerView<T>; reload: () => void };

function useLayer<T>(key: string | null, load: (signal: AbortSignal) => Promise<Maybe<T>>, pollMs: number | null = null): Layer<T> {
  const resource = usePolled<Maybe<T>>(key, load, pollMs);
  return { view: layerView(resource), reload: resource.reload };
}

/**
 * The view of one polled resource. Data left over from the previous key (`stale`: the user
 * switched stocks or dates and the new one is still loading) is never shown as ready: it
 * would put the previous stock's numbers under the new stock's name.
 */
export function layerView<T>(resource: { data: Maybe<T> | null; stale?: boolean; error: { message: string } | null }): LayerView<T> {
  let view: LayerView<T>;
  if (resource.stale) view = { phase: "loading" };
  else if (resource.data) view = resource.data.available ? { phase: "ready", data: resource.data.data } : { phase: "unavailable" };
  else if (resource.error) view = { phase: "error", message: resource.error.message };
  else view = { phase: "loading" };
  return view;
}

export function useStockSentiment(symbol: string, asOf: string | null) {
  const media = useLayer<StockMedia>(`sent-media|${symbol}|${asOf ?? ""}`, (signal) => getStockMedia(symbol, asOf, 30, { signal }));
  const crowd = useLayer<StockCrowd>(`sent-crowd|${symbol}|${asOf ?? ""}`, (signal) => getStockCrowd(symbol, asOf, 30, { signal }));
  return { media, crowd };
}

const HEAT_REFRESH_MS = 10 * 60_000;

export function useMarketSentiment() {
  const media = useLayer<MarketMedia>("sent-market-media", (signal) => getMarketMedia(null, 5, { signal }), HEAT_REFRESH_MS);
  const crowd = useLayer<MarketCrowd>("sent-market-crowd", (signal) => getMarketCrowd(null, 5, { signal }), HEAT_REFRESH_MS);
  return { media, crowd };
}

/** Both layers answered "not available": the section / card is omitted entirely. */
export const bothUnavailable = (a: LayerView<unknown>, b: LayerView<unknown>) => a.phase === "unavailable" && b.phase === "unavailable";
