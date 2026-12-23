import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountHook } from "@/lib/testing/hook-host";

const page = vi.hoisted(() => ({ search: "", replace: vi.fn() }));

vi.mock("react", async (original) => ({
  ...(await original<object>()),
  ...(await import("@/lib/testing/hook-host")).hooks,
}));
vi.mock("next/navigation", () => ({
  useRouter: () => page,
  useSearchParams: () => new URLSearchParams(page.search),
}));
vi.mock("@/lib/api/session", () => ({ useSession: () => ({ phase: "ready", user: { id: "u1" } }) }));
vi.mock("@/features/screener/use-screener-meta", async () => ({
  useScreenerMeta: () => ({ meta: fixtures.META, error: null }),
}));
vi.mock("@/lib/api/strategy-lab", () => ({
  getLabMeta: vi.fn(async () => ({ llm_enabled: true, panel: { available: true } })),
  listRuns: vi.fn(async () => ({ items: [], total: 0 })),
  getRun: vi.fn(),
  proposeStrategy: vi.fn(),
  submitRun: vi.fn(),
}));

import * as fixtures from "@/features/screener/fixtures";
import { getRun, submitRun } from "@/lib/api/strategy-lab";
import type { StrategyRun } from "@/lib/api/strategy-lab-types";
import { StrategyLabSection, type StrategyLabViewProps } from "./strategy-lab-section";

const run = (id: string, status: string) => ({ id, status }) as StrategyRun;
const mount = () => mountHook(() => StrategyLabSection().props as StrategyLabViewProps);

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  page.search = "view=lab";
  // As the router does: the new address reaches the next render.
  page.replace.mockImplementation((href: string) => {
    page.search = href.split("?")[1] ?? "";
  });
  vi.stubGlobal("window", {
    setTimeout,
    clearTimeout,
    get location() {
      return { search: `?${page.search}` };
    },
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("StrategyLabSection", () => {
  it("opens the run named by ?run= once and shows it", async () => {
    page.search = "view=lab&run=r1";
    vi.mocked(getRun).mockResolvedValue(run("r1", "done"));
    const lab = mount();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(lab.current.run).toMatchObject({ id: "r1", status: "done" });
    expect(lab.current.selectedId).toBe("r1");
    expect(vi.mocked(getRun).mock.calls).toEqual([["r1"]]);
  });

  it("puts a submitted combination in the address and polls it without loading it again", async () => {
    vi.mocked(submitRun).mockResolvedValue(run("r2", "queued"));
    vi.mocked(getRun).mockResolvedValue(run("r2", "done"));
    const lab = mount();
    await vi.advanceTimersByTimeAsync(0);
    lab.current.onQuickSubmit();
    await vi.advanceTimersByTimeAsync(0);
    expect(page.search).toContain("run=r2");
    expect(getRun).not.toHaveBeenCalled(); // not taken for a link to open
    await vi.advanceTimersByTimeAsync(60_000);
    expect(lab.current.run?.status).toBe("done");
    expect(getRun).toHaveBeenCalledTimes(1);
  });

  it("shows a refused combination under its own form", async () => {
    vi.mocked(submitRun).mockRejectedValue(new Error("Failed to fetch"));
    const lab = mount();
    await vi.advanceTimersByTimeAsync(0);
    lab.current.onQuickSubmit();
    await vi.advanceTimersByTimeAsync(0);
    expect(lab.current).toMatchObject({ error: null, quickSubmitting: false });
    expect(lab.current.quickError).toContain("無法連線");
  });
});
