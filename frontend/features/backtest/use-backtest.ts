"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { createBacktest, getBacktest, type MarketCode } from "@/lib/api/endpoints";
import { isAbortError } from "@/lib/api/errors";
import type { BacktestJob } from "@/lib/api/types";
import { today } from "@/lib/format";
import { type BacktestPeriod, periodStart, pollBacktest } from "./backtest-logic";

export type BacktestForm = {
  period: BacktestPeriod;
  /** Only read when `period` is "custom". */
  start: string;
  /** null = 台股規則（手續費 0.1425% 最低 20 元、證交稅 0.3%/ETF 0.1%）。 */
  feeBps: number | null;
  slippageBps: number;
  sellTaxBps: number | null;
  initialCapital: number;
  entryScore: number;
  exitScore: number;
  useMarketFilter: boolean;
  useChipFilter: boolean;
};

const initialForm: BacktestForm = {
  period: "all",
  start: "",
  feeBps: null,
  slippageBps: 5,
  sellTaxBps: null,
  initialCapital: 1_000_000,
  entryScore: 70,
  exitScore: 45,
  useMarketFilter: false,
  useChipFilter: false,
};

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        window.clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      },
      { once: true },
    );
  });
}

export function useBacktest(
  query: { symbol: string; benchmark: string; asOf: string; market: MarketCode },
  onError: (message: string | null) => void,
) {
  const [form, setForm] = useState<BacktestForm>(initialForm);
  const [job, setJob] = useState<BacktestJob | null>(null);
  const [loading, setLoading] = useState(false);
  // Polling stopped before the job finished; the job is kept so it can be asked for again.
  const [stalled, setStalled] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  const updateForm = useCallback(
    (patch: Partial<BacktestForm>) => setForm((current) => ({ ...current, ...patch })),
    [],
  );

  const reset = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setJob(null);
    setLoading(false);
    setStalled(false);
  }, []);

  useEffect(() => reset, [reset]);

  const poll = async (jobId: string, signal: AbortSignal) => {
    const last = await pollBacktest({
      read: () => getBacktest(jobId, { signal }),
      wait: (ms) => wait(ms, signal),
      onJob: setJob,
    });
    if (last.status === "failed") throw new Error(last.error ?? "回測失敗");
    if (last.status !== "completed") setStalled(true);
  };

  /** Start one request-and-poll session, replacing any that is still going. */
  const follow = async (work: (signal: AbortSignal) => Promise<void>) => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setStalled(false);
    onError(null);
    try {
      await work(controller.signal);
    } catch (error) {
      if (isAbortError(error)) return;
      // A job already created stays on screen with 再查一次.
      setStalled(true);
      onError(error instanceof Error ? error.message : "無法完成回測");
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        setLoading(false);
      }
    }
  };

  /** Ask again for the job on screen, without submitting it a second time. */
  const recheck = async () => {
    if (job) await follow((signal) => poll(job.id, signal));
  };

  const run = async (event?: FormEvent) => {
    event?.preventDefault();
    setJob(null);
    await follow(async (signal) => {
      const created = await createBacktest(
        {
          symbol: query.symbol.trim(),
          benchmark: query.benchmark.trim() || null,
          market: form.useMarketFilter ? query.market : null,
          strategy_version: "regime_v1",
          start: periodStart(form.period, form.start, query.asOf),
          end: query.asOf,
          entry_score: form.entryScore,
          exit_score: form.exitScore,
          fee_bps: form.feeBps,
          slippage_bps: form.slippageBps,
          sell_tax_bps: form.sellTaxBps,
          initial_capital: form.initialCapital,
          include_live_today: query.asOf === today(),
          use_chip_filter: form.useChipFilter,
          chip_entry_score: 55,
          chip_exit_score: 40,
        },
        { signal },
      );
      setJob(created);
      await poll(created.id, signal);
    });
  };

  return { form, updateForm, job, loading, stalled, run, recheck, reset };
}
