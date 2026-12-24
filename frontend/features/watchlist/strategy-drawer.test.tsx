import { Children, isValidElement, type ReactElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WatchlistItem } from "@/lib/api/types";
import { mountHook } from "@/lib/testing/hook-host";

vi.mock("react", async (original) => ({
  ...(await original<typeof import("react")>()),
  ...(await import("@/lib/testing/hook-host")).hooks,
}));

const calls = vi.hoisted(() => ({ createDebateAnalysis: vi.fn(), askStrategyQuestion: vi.fn() }));
vi.mock("@/lib/api/endpoints", () => calls);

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

import { StockPlaybook } from "@/features/playbook/stock-playbook";
import { StrategyDrawer } from "./strategy-drawer";
import { emptyEntry } from "./strategy-entry";

type Node = ReactElement<{ children?: ReactNode; onClick?: () => void }>;
const nodes = (root: ReactNode): Node[] =>
  Children.toArray(root).flatMap((child) =>
    isValidElement(child) ? [child as Node, ...nodes((child as Node).props.children)] : [],
  );
const text = (root: ReactNode): string =>
  Children.toArray(root)
    .map((child) => (isValidElement(child) ? text((child as Node).props.children) : String(child)))
    .join("");

const update = vi.fn();
const mount = () =>
  mountHook(() =>
    StrategyDrawer({
      item: { symbol: "2383.TW", name: "台光電", market: "TW" } as WatchlistItem,
      entry: emptyEntry,
      update,
      onClose: () => {},
      onBacktest: () => {},
    }),
  );
const hasPanel = (root: ReactNode) => nodes(root).some((node) => node.type === StockPlaybook);
const press = (root: ReactNode, label: string) =>
  nodes(root).find((node) => node.type === "button" && text(node) === label)!.props.onClick!();

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("document", { activeElement: null });
  vi.stubGlobal("HTMLElement", class {});
});
afterEach(() => vi.unstubAllGlobals());

describe("the drawer when the debate endpoint answers", () => {
  it("switches to the new debate if the old flow was not used", () => {
    const drawer = mount();
    expect(hasPanel(drawer.current)).toBe(false);
    answer.open();
    expect(hasPanel(drawer.current)).toBe(true);
  });

  it("keeps an old request already sent on screen, with its progress and error", async () => {
    let fail: (error: Error) => void = () => {};
    calls.createDebateAnalysis.mockReturnValue(new Promise((_, reject) => (fail = reject)));
    const drawer = mount();
    press(drawer.current, "產生策略分析");
    answer.open();
    expect(hasPanel(drawer.current)).toBe(false);
    expect(text(drawer.current)).toContain("處理中…");
    fail(new Error("模型沒有回應"));
    await vi.waitFor(() => expect(text(drawer.current)).toContain("模型沒有回應"));
    expect(hasPanel(drawer.current)).toBe(false);
  });
});
