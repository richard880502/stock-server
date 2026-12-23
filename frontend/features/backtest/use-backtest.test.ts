import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { mountHook } from "@/lib/testing/hook-host";

vi.mock("react", async (original) => ({
  ...(await original<object>()),
  ...(await import("@/lib/testing/hook-host")).hooks,
}));
vi.mock("@/lib/api/endpoints", () => ({ createBacktest: vi.fn(), getBacktest: vi.fn() }));

import { createBacktest, getBacktest } from "@/lib/api/endpoints";
import type { BacktestJob } from "@/lib/api/types";
import { useBacktest } from "./use-backtest";

const job = (status: string) => ({ id: "job-1", status, error: null, result: null }) as BacktestJob;
const query = { symbol: "2330.TW", benchmark: "", asOf: "2026-12-23", market: "TW" as const };

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("checks a slow job again without submitting it a second time", async () => {
  vi.mocked(createBacktest).mockResolvedValue(job("queued"));
  vi.mocked(getBacktest).mockResolvedValue(job("running"));
  const hook = mountHook(() => useBacktest(query, () => {}));

  void hook.current.run();
  await vi.advanceTimersByTimeAsync(10 * 60_000);
  expect(hook.current).toMatchObject({ stalled: true, loading: false, job: { id: "job-1", status: "running" } });

  vi.mocked(getBacktest).mockResolvedValue(job("completed"));
  await hook.current.recheck();
  expect(hook.current).toMatchObject({ stalled: false, loading: false, job: { status: "completed" } });
  expect(createBacktest).toHaveBeenCalledTimes(1);
  expect(vi.mocked(getBacktest).mock.calls.every(([id]) => id === "job-1")).toBe(true);
});
