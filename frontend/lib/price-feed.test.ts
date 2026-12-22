import { afterEach, describe, expect, it, vi } from "vitest";
import { followHistory, type History } from "./price-feed";

const raw: History = { candles: [], provisional: true };
const adjusted: History = { candles: [], provisional: false };

describe("followHistory", () => {
  afterEach(() => vi.useRealTimers());

  it("loads again until the adjusted series arrives, surviving a failed re-check", async () => {
    vi.useFakeTimers();
    const load = vi
      .fn<() => Promise<History>>()
      .mockResolvedValueOnce(raw)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(adjusted);
    const seen: History[] = [];
    const done = followHistory(load, (history) => seen.push(history), new AbortController().signal);
    await vi.runAllTimersAsync();
    await done;
    expect(seen).toEqual([raw, adjusted]);
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("stops when the chart goes away", async () => {
    vi.useFakeTimers();
    const load = vi.fn<() => Promise<History>>().mockResolvedValue(raw);
    const controller = new AbortController();
    const done = followHistory(load, () => {}, controller.signal);
    await vi.advanceTimersByTimeAsync(1);
    controller.abort();
    await vi.runAllTimersAsync();
    await done;
    expect(load).toHaveBeenCalledTimes(1);
  });
});
