import { Children, isValidElement, type ReactElement, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { mountHook } from "@/lib/testing/hook-host";

vi.mock("react", async (original) => ({
  ...(await original<typeof import("react")>()),
  ...(await import("@/lib/testing/hook-host")).hooks,
  useSyncExternalStore: (_subscribe: unknown, get: () => unknown) => get(),
}));

const runDebate = vi.hoisted(() => vi.fn());
vi.mock("@/lib/dashboard-context", () => ({
  useDashboard: () => ({
    query: { symbol: "2330.TW", asOf: "2026-11-27" },
    llmStatus: { configured: true, model: "m" },
    signalData: { signal: { symbol: "2330.TW", as_of: "2026-11-27" } },
    llm: { streamedGuide: "", runDebate },
  }),
}));

/** The endpoint's first answer arrives when the test calls `answer.open()`. */
const answer = vi.hoisted(() => ({ open: () => {} }));
vi.mock("@/features/playbook/use-debate", async () => {
  const { useState } = await import("react");
  return {
    useDebate: () => {
      const [open, setOpen] = useState(false);
      answer.open = () => setOpen(true);
      return { open };
    },
  };
});

import { DebateWithRule } from "@/features/playbook/stock-playbook";
import { AiRail } from "./ai-rail";

type Node = ReactElement<{ children?: ReactNode; onClick?: () => void }>;
const nodes = (root: ReactNode): Node[] =>
  Children.toArray(root).flatMap((child) =>
    isValidElement(child) ? [child as Node, ...nodes((child as Node).props.children)] : [],
  );
const oldButton = (root: ReactNode) =>
  nodes(root).find((node) => node.type === "button" && node.props.children === "多空辯論");
const hasPanel = (root: ReactNode) => nodes(root).some((node) => node.type === DebateWithRule);

describe("the rail when the debate endpoint answers", () => {
  it("switches to the new debate if the old one was not started", () => {
    const rail = mountHook(() => AiRail({ symbol: "2330.TW", name: null }));
    expect(oldButton(rail.current)).toBeDefined();
    answer.open();
    expect(hasPanel(rail.current)).toBe(true);
    expect(oldButton(rail.current)).toBeUndefined();
  });

  it("does not hold the old view on another stock", () => {
    let symbol = "2330.TW";
    const rail = mountHook(() => AiRail({ symbol, name: null }));
    oldButton(rail.current)!.props.onClick!();
    expect(runDebate).toHaveBeenCalledTimes(1);
    symbol = "2317.TW";
    answer.open();
    expect(hasPanel(rail.current)).toBe(true);
  });

  it("does not swap the old run away on the same stock", () => {
    const rail = mountHook(() => AiRail({ symbol: "2330.TW", name: null }));
    oldButton(rail.current)!.props.onClick!();
    answer.open();
    expect(hasPanel(rail.current)).toBe(false);
    expect(oldButton(rail.current)).toBeDefined();
  });
});
