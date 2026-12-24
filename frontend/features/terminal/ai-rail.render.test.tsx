import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DebateReport } from "@/lib/api/types";

const dashboard = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock("@/lib/dashboard-context", () => ({ useDashboard: () => dashboard.current }));

const playbook = vi.hoisted(() => ({ debate: {} as Record<string, unknown> }));
vi.mock("@/features/playbook/use-debate", async (original) => ({
  ...(await original<typeof import("@/features/playbook/use-debate")>()),
  useDebate: () => playbook.debate,
}));

import { DEBATE_DONE } from "@/features/playbook/fixtures";
import { AI_NEVER_CHANGES } from "@/features/playbook/debate-panel";
import { initialDebateState } from "@/features/playbook/use-debate";
import { AiRail } from "./ai-rail";

const REPORT = {
  symbol: "2330.TW",
  model: "m",
  judge_model: "m",
  prompt_version: "debate_v4",
  as_of: "2026-11-27",
  data_sufficient: true,
  bull_case: { stance: "bullish", thesis: "多方", key_evidence: [], counterpoints_to_address: [] },
  bear_case: { stance: "bearish", thesis: "空方", key_evidence: [], counterpoints_to_address: [] },
  judgement: {
    headline: "台積電專屬裁決",
    stance: "cautious",
    operation_guide: "台積電專屬操作",
    key_evidence: [],
    risk_warnings: [],
    scenarios: [],
    limitations: [],
  },
  risk_review: null,
} as unknown as DebateReport;

/** The shared LLM state holds finished results for `querySymbol`. */
function setDashboard(querySymbol: string) {
  dashboard.current = {
    query: { symbol: querySymbol, asOf: "2026-11-27", benchmark: "^TWII", market: "TW" },
    llmStatus: { configured: true, model: "m" },
    signalData: { signal: null, marketEnvironment: null, chipFlow: null, loading: false, syncWait: null },
    llm: {
      streaming: false,
      streamedGuide: "台積電專屬判讀",
      streamModel: "m",
      streamError: null,
      streamSyncWait: null,
      debating: false,
      debateReport: REPORT,
      debateError: null,
      debateSyncWait: null,
      runStream: () => {},
      runDebate: () => {},
      cancelStreamSync: () => {},
      cancelDebateSync: () => {},
    },
  };
}

const html = (symbol: string) =>
  renderToStaticMarkup(<AiRail symbol={symbol} name={null} showSignal={false} variant="page" />);

/** What the hook answers: switched off (or not answered yet), or open with a finished debate. */
function setDebate(open: boolean) {
  playbook.debate = {
    ...initialDebateState(open),
    loaded: open,
    debate: open ? DEBATE_DONE : null,
    start: () => {},
    refresh: () => {},
  };
}

beforeEach(() => setDebate(false));

describe("AiRail while the playbook debate is switched off", () => {
  it("keeps the older debate button, result and follow-up, with no new panel", () => {
    setDashboard("2330.TW");
    const out = html("2330.TW");
    for (const text of ["重新辯論", "多空辯論裁決", "策略追問"]) expect(out).toContain(text);
    expect(out).not.toContain(AI_NEVER_CHANGES);
  });
});

describe("AiRail with the playbook debate open", () => {
  it.each(["page", "terminal"] as const)("replaces the older debate on the %s rail", (variant) => {
    setDashboard("2330.TW");
    setDebate(true);
    const out = renderToStaticMarkup(<AiRail symbol="2330.TW" name={null} variant={variant} showSignal={false} />);
    expect(out).toContain(AI_NEVER_CHANGES);
    expect(out).toContain("反方最強理由");
    expect(out).toContain("台積電專屬判讀");
    expect(out).toContain("產生 AI 判讀");
    for (const text of ["重新辯論", "台積電專屬裁決", "策略追問"]) expect(out).not.toContain(text);
  });

  it("still shows a stored debate when no model is configured", () => {
    setDashboard("2330.TW");
    dashboard.current.llmStatus = { configured: false, model: null };
    setDebate(true);
    expect(html("2330.TW")).toContain("反方最強理由");
  });
});

describe("AiRail and the shared LLM state", () => {
  it("shows the results on the rail of the stock they were generated for", () => {
    setDashboard("2330.TW");
    const out = html("2330.TW");
    expect(out).toContain("台積電專屬判讀");
    expect(out).toContain("台積電專屬裁決");
  });

  it("never shows them on another stock's rail while the query has not switched yet", () => {
    // /stock/2317.TW has just mounted; the provider still holds 2330's query and results.
    setDashboard("2330.TW");
    const out = html("2317.TW");
    expect(out).not.toContain("台積電專屬判讀");
    expect(out).not.toContain("台積電專屬裁決");
    expect(out).not.toContain("台積電專屬操作");
  });
});
