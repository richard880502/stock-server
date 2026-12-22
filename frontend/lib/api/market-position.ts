/**
 * 大盤位置: where a market index stands. The JSON mirrors
 * src/quant_signal/domain/market_position.py; percentages are percent (5.0 = 5%).
 */
import { apiUrl, fetchJson } from "./client";

type Init = Pick<RequestInit, "signal">;

export type MarketPosition = {
  market: "TW" | "TWO";
  /** Both null while nothing has been collected. */
  latest_date: string | null;
  latest_close: number | null;
  history_sessions: number;
  high: { close: number; date: string; distance_pct: number } | null;
  low_since_high: { close: number; date: string; rebound_pct: number } | null;
  averages: { window: number; value: number | null; distance_pct: number | null }[];
  phase: { direction: "up" | "down"; start_date: string; start_close: number; change_pct: number } | null;
};

export function getMarketPosition(market: "TW" | "TWO", asOf: string, init?: Init): Promise<MarketPosition> {
  return fetchJson<MarketPosition>(
    apiUrl(`/api/v1/market-positions/${market}?as_of=${encodeURIComponent(asOf)}`),
    init,
  );
}
