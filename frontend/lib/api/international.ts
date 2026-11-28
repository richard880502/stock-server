/**
 * Types and endpoint function for 國際連動資料 (GET /api/v1/market/international). They
 * mirror src/quant_signal/domain/international.py; every nullable backend field is typed
 * nullable, and fields may be absent when this frontend is newer than the API (test `== null`).
 *
 * `date` is the date a value refers to in its own market (US session date; for the TX night
 * session the Taiwan trading date it is booked under), not the fetch date. Changes are in the
 * series' own unit, `change_pct` in percent (-0.5 = -0.5%).
 */
import { apiUrl, fetchJson } from "./client";

type Init = RequestInit;

export type InternationalSeriesKey = "tx_night" | "nasdaq100" | "sp500" | "vix" | "tsm_adr" | "usdtwd";

export type InternationalPoint = { date: string; value: number };

export type InternationalSeries = {
  key: InternationalSeriesKey | string;
  label: string;
  unit: string;
  value: number | null;
  change: number | null;
  change_pct: number | null;
  date: string | null;
  /** When this system could first know the value. */
  available_at: string | null;
  /** The newest value that should exist by now does not. */
  stale: boolean;
  source: string | null;
  /** TX night session: the previous day session's settlement the change is measured from. */
  reference_price: number | null;
  contract: string | null;
  volume: number | null;
  high: number | null;
  low: number | null;
  /** The last 20 points, oldest first (sparkline). */
  history: InternationalPoint[];
};

export type TsmAdrPremium = {
  premium_pct: number;
  adr_usd: number;
  adr_date: string;
  usdtwd: number;
  usdtwd_date: string;
  close_2330: number;
  close_2330_date: string;
  shares_per_adr: number;
};

export type InternationalLinkage = {
  as_of: string;
  series: InternationalSeries[];
  tsm_adr_premium: TsmAdrPremium | null;
  /** Sources that are switched off, have no data yet, or have no reliable free source. */
  notice: string[];
  notes: string[];
};

export const getMarketInternational = (asOf?: string | null, init?: Init) =>
  fetchJson<InternationalLinkage>(
    apiUrl(`/api/v1/market/international${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`),
    init,
  );
