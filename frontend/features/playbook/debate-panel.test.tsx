import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { StrategyEntry } from "@/features/watchlist/strategy-entry";
import type { DebateReport, WatchlistItem } from "@/lib/api/types";

vi.mock("@/lib/api/session", () => ({ useSession: () => ({ user: null }) }));

const hook = vi.hoisted(() => ({ debate: {} as Record<string, unknown> }));
vi.mock("./use-debate", async (original) => ({
  ...(await original<typeof import("./use-debate")>()),
  useDebate: () => hook.debate,
}));

import { StrategyDrawer } from "@/features/watchlist/strategy-drawer";
import {
  AI_NEVER_CHANGES,
  closeOnEscape,
  DebatePanel,
  DebateResultView,
  NO_CLAIM,
  NOT_FINISHED,
  RETURNED,
  START_LABEL,
  TIMED_OUT,
} from "./debate-panel";
import { DEBATE_DONE, DEBATE_FAILED, DEBATE_RUNNING, DISCLAIMER } from "./fixtures";
import { type DebateControl, initialDebateState } from "./use-debate";

const control = (patch: Partial<DebateControl> = {}): DebateControl => ({
  ...initialDebateState(true),
  loaded: true,
  start: () => {},
  refresh: () => {},
  ...patch,
});

const html = (patch: Partial<DebateControl> = {}) => renderToStaticMarkup(<DebatePanel debate={control(patch)} />);
const result = DEBATE_DONE.result!;

describe("DebatePanel", () => {
  it("offers to start when there is no result, saying what it costs", () => {
    const out = html();
    expect(out).toContain(START_LABEL);
    expect(out).toContain(AI_NEVER_CHANGES);
  });

  it("shows a stored result directly, in the order of the spec", () => {
    const out = html({ debate: DEBATE_DONE });
    const order = ["12/23 已辯過，不用額度", "裁判附註", "有保留", "反方最強理由", "正方最強理由", "反方逐條論點", "正方逐條論點", "接下來留意"];
    const at = order.map((text) => out.indexOf(text));
    expect(at.every((index) => index >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    expect(out).toContain(AI_NEVER_CHANGES);
    expect(out).toContain(DISCLAIMER);
    expect(out).not.toContain(START_LABEL);
  });

  it("never puts the strongest counter-argument behind a fold", () => {
    const out = html({ debate: DEBATE_DONE });
    const before = out.slice(0, out.indexOf("反方最強理由"));
    expect(before).not.toContain("<details");
  });

  it("folds a returned claim but keeps its reason and failed check to open", () => {
    const out = html({ debate: DEBATE_DONE });
    const folded = out.slice(out.indexOf("<details"), out.indexOf("</details>"));
    for (const text of ["<summary>", RETURNED, "股價已經跌破均線。", "收盤低於季線：不成立"]) expect(folded).toContain(text);
  });

  it("says so when a side has no claim left", () => {
    const empty = { claims: [], strongest: null, concede: null, note: null };
    const out = renderToStaticMarkup(<DebateResultView result={{ ...result, bear: empty }} />);
    expect(out).toContain(NO_CLAIM);
  });

  it("shows the stage while running, without a start button", () => {
    const out = html({ debate: { ...DEBATE_RUNNING, stage: "checking" } });
    expect(out).toContain('<li aria-current="step">查核引用</li>');
    expect(out).toContain("裁判中");
    expect(out).not.toContain(START_LABEL);
  });

  it("says it stopped waiting and offers to look again", () => {
    const out = html({ debate: DEBATE_RUNNING, timedOut: true });
    expect(out).toContain(TIMED_OUT);
    expect(out).toContain("再查一次");
  });

  it.each([
    [{ debate: { ...DEBATE_FAILED, error: null } }, NOT_FINISHED],
    [{ problem: { kind: "closed", message: "辯論功能尚未開放" } }, "辯論功能尚未開放。"],
    [{ problem: { kind: "quota", message: "明天再試" } }, "今天的額度用完了：明天再試"],
    [{ problem: { kind: "llm", message: "LLM is not configured: x" } }, "LLM 尚未設定"],
    [{ problem: { kind: "unavailable", message: "這檔資料不足，不能辯論" } }, "這檔資料不足，不能辯論"],
    [{ problem: { kind: "other", message: "斷線" } }, "沒有送出：斷線"],
    [{ loadError: "斷線" }, "辯論結果讀取失敗：斷線"],
  ] as const)("has its own text for %o", (patch, text) => {
    expect(html(patch)).toContain(text);
  });

  it("leaves what happened to the quota to the server's reason", () => {
    const out = html({ debate: { ...DEBATE_FAILED, error: "辯論中斷了，可以重新啟動。" } });
    expect(out).toContain("辯論中斷了，可以重新啟動。");
    expect(out).not.toContain("退回");
    expect(out).toContain(START_LABEL);
  });
});

describe("facts", () => {
  const fact = result.facts.find((item) => item.id === "market.distance_pct")!;

  it("makes every number a button, so click, Enter and Space all open it", () => {
    const out = renderToStaticMarkup(<DebateResultView result={result} />);
    expect(out).toContain('<button type="button" class="pbd-num" aria-expanded="false">-6.4%</button>');
    expect(out).not.toContain(fact.source);
  });

  it("shows label, source and date of the opened number", () => {
    const out = renderToStaticMarkup(<DebateResultView result={result} defaultOpen="S1.text.1" />);
    expect(out).toContain('aria-expanded="true"');
    for (const text of [fact.label, fact.source, fact.as_of]) expect(out).toContain(text);
  });

  it("closes on Escape and hands focus back, leaving other keys alone", () => {
    const event = { key: "Enter", preventDefault: vi.fn(), stopPropagation: vi.fn() };
    const trigger = { focus: vi.fn() };
    const close = vi.fn();
    closeOnEscape(event, trigger, close);
    closeOnEscape({ ...event, key: "Escape" }, null, close);
    expect(close).not.toHaveBeenCalled();
    expect(event.preventDefault).not.toHaveBeenCalled();
    closeOnEscape({ ...event, key: "Escape" }, trigger, close);
    expect(close).toHaveBeenCalledTimes(1);
    expect(trigger.focus).toHaveBeenCalledTimes(1);
    expect(event.preventDefault).toHaveBeenCalledTimes(1);
  });
});

describe("the watchlist drawer", () => {
  const report = {
    as_of: "2026-11-27",
    bull_case: { thesis: "舊多方", key_evidence: [] },
    bear_case: { thesis: "舊空方", key_evidence: [] },
    judgement: {
      headline: "舊版結論",
      stance: "neutral",
      operation_guide: "舊版做法",
      key_evidence: [],
      risk_warnings: [],
      scenarios: [],
      limitations: [],
    },
  } as unknown as DebateReport;
  const entry: StrategyEntry = { held: false, report, previous: null, messages: [], dataThrough: null, flowsThrough: null };
  const drawer = () =>
    renderToStaticMarkup(
      <StrategyDrawer
        item={{ symbol: "2383.TW", name: "台光電", market: "TW" } as WatchlistItem}
        entry={entry}
        update={() => {}}
        onClose={() => {}}
        onBacktest={() => {}}
      />,
    );

  it("is unchanged while the feature is off", () => {
    hook.debate = control({ open: false, loaded: false });
    const out = drawer();
    for (const text of ["你的關注方式", "重新分析", "舊版結論", "追問策略"]) expect(out).toContain(text);
    expect(out).not.toContain(AI_NEVER_CHANGES);
  });

  it("shows the rule card, the same debate and the old record folded and read-only", () => {
    hook.debate = control({ debate: DEBATE_DONE });
    const out = drawer();
    for (const text of ['aria-label="進出場"', "反方最強理由", "<summary>舊版策略研究紀錄</summary>", "舊版結論"]) {
      expect(out).toContain(text);
    }
    for (const text of ["你的關注方式", "重新分析", "追問策略"]) expect(out).not.toContain(text);
  });
});
