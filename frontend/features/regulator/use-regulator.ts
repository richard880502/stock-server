"use client";

import { usePolled } from "@/features/paper/use-paper-data";
import { layerView, type Layer } from "@/features/sentiment/use-sentiment";
import {
  getRegulatorDaily,
  getRegulatorNotices,
  type RegulatorDailyCounts,
  type RegulatorNoticePage,
} from "@/lib/api/regulator";

/** The home block shows this many of the newest notices. */
export const HOME_ITEMS = 6;
/** Penalties shown on a stock page. */
export const STOCK_ITEMS = 5;
const REFRESH_MS = 30 * 60_000;

export function useMarketRegulator() {
  const notices = usePolled<Awaited<ReturnType<typeof getRegulatorNotices>>>(
    "reg-market-notices",
    (signal) => getRegulatorNotices({ limit: HOME_ITEMS }, { signal }),
    REFRESH_MS,
  );
  const daily = usePolled<Awaited<ReturnType<typeof getRegulatorDaily>>>(
    "reg-market-daily",
    (signal) => getRegulatorDaily({}, { signal }),
    REFRESH_MS,
  );
  const list: Layer<RegulatorNoticePage> = { view: layerView(notices), reload: notices.reload };
  const counts: Layer<RegulatorDailyCounts> = { view: layerView(daily), reload: daily.reload };
  return { notices: list, daily: counts };
}

/** The penalties naming one stock, point-in-time for `asOf` (null = today). */
export function useStockPenalties(symbol: string, asOf: string | null): Layer<RegulatorNoticePage> {
  const resource = usePolled<Awaited<ReturnType<typeof getRegulatorNotices>>>(
    `reg-stock|${symbol}|${asOf ?? ""}`,
    (signal) => getRegulatorNotices({ kind: "penalty", symbol, asOf, limit: STOCK_ITEMS }, { signal }),
  );
  return { view: layerView(resource), reload: resource.reload };
}
