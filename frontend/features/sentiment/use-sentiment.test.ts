import { describe, expect, it } from "vitest";
import { layerView } from "./use-sentiment";

const ok = <T,>(data: T) => ({ available: true as const, data });

describe("layerView", () => {
  it("data left over from the previous stock is shown as loading, never as ready", () => {
    // usePolled keeps the previous key's data while the new key loads and flags it stale
    const view = layerView({ data: ok({ symbol: "2330.TW", today: { count: 12 } }), stale: true, error: null });
    expect(view).toEqual({ phase: "loading" });
  });
  it("current data is ready; an older API is unavailable; errors and empties as before", () => {
    expect(layerView({ data: ok({ symbol: "2317.TW" }), stale: false, error: null })).toEqual({
      phase: "ready",
      data: { symbol: "2317.TW" },
    });
    expect(layerView({ data: { available: false as const }, stale: false, error: null })).toEqual({ phase: "unavailable" });
    expect(layerView({ data: null, stale: false, error: new Error("斷線") })).toEqual({ phase: "error", message: "斷線" });
    expect(layerView({ data: null, stale: false, error: null })).toEqual({ phase: "loading" });
  });
});
