/* eslint-disable react-hooks/rules-of-hooks -- a hook harness, not a component */
import { beforeEach, describe, expect, it, vi } from "vitest";

// A tiny hook harness: record the effect and its dependencies instead of rendering.
const recorded = { effects: [] as { run: () => void | (() => void); deps: unknown[] }[] };
vi.mock("react", () => ({
  useState: (initial: unknown) => [initial, vi.fn()],
  useEffect: (run: () => void | (() => void), deps: unknown[]) => {
    recorded.effects.push({ run, deps });
  },
}));

let session: { phase: string; user: { id: string } | null } = { phase: "loading", user: null };
vi.mock("@/lib/api/session", () => ({ useSession: () => session }));

const getDataHealthStatus = vi.fn(() => new Promise(() => {}));
vi.mock("@/lib/api/data-health", () => ({ getDataHealthStatus: () => getDataHealthStatus() }));

import { useDataHealthStatus } from "./use-data-health-status";

function mountHook() {
  recorded.effects = [];
  useDataHealthStatus();
  return recorded.effects[0];
}

describe("useDataHealthStatus", () => {
  beforeEach(() => {
    getDataHealthStatus.mockClear();
    vi.stubGlobal("window", {
      setInterval: () => 1,
      clearInterval: () => {},
    });
  });

  it("does not ask before the session has loaded", () => {
    session = { phase: "loading", user: null };
    mountHook().run();
    expect(getDataHealthStatus).not.toHaveBeenCalled();
  });

  it("asks right away once a user is signed in, and again when the user changes", () => {
    session = { phase: "ready", user: { id: "u1" } };
    const first = mountHook();
    first.run();
    expect(getDataHealthStatus).toHaveBeenCalledTimes(1);
    // same session on the next render: same dependencies, so no reload and no loop
    expect(mountHook().deps).toEqual(first.deps);
    // signing in as somebody else changes the dependencies, so the effect reloads
    session = { phase: "ready", user: { id: "u2" } };
    expect(mountHook().deps).not.toEqual(first.deps);
    // a new object for the same user does not
    session = { phase: "ready", user: { id: "u1" } };
    expect(mountHook().deps).toEqual(first.deps);
  });

  it("reloads when the session goes from loading to ready", () => {
    session = { phase: "loading", user: null };
    const before = mountHook();
    session = { phase: "ready", user: null };
    expect(mountHook().deps).not.toEqual(before.deps);
  });
});
