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
import { closeOnEscape, DebatePanel, DebateResultView, type RuleConclusion } from "./debate-panel";
import {
  AI_NEVER_CHANGES,
  claimsTitle,
  INSUFFICIENT,
  NO_CLAIM,
  NONE_ADOPTED,
  NOT_FINISHED,
  NOT_RULED,
  relabel,
  RERUN_FAILED,
  RESTART_LABEL,
  RETURNED,
  SEE_CARD,
  SLOWER,
  START_LABEL,
  statusText,
  TIMED_OUT,
  viewLabel,
} from "./debate-text";
import {
  DEBATE_DONE,
  DEBATE_ENTER_CAUTION,
  DEBATE_FAILED,
  DEBATE_NOT_LISTED,
  DEBATE_OUTDATED,
  DEBATE_OUTDATED_V2,
  DEBATE_PREVIEW,
  DEBATE_RUNNING,
  DEBATE_V3,
  DISCLAIMER,
  VERDICTS,
} from "./fixtures";
import { type DebateControl, initialDebateState } from "./use-debate";

const control = (patch: Partial<DebateControl> = {}): DebateControl => ({
  ...initialDebateState(true),
  loaded: true,
  start: () => {},
  refresh: () => {},
  ...patch,
});

const html = (patch: Partial<DebateControl> = {}, rule: RuleConclusion | null = null) =>
  renderToStaticMarkup(<DebatePanel debate={control(patch)} rule={rule} />);
/** What the reader sees, without tags. */
const plain = (markup: string) => markup.replace(/<[^>]*>/g, "");
const result = DEBATE_DONE.result!;
const count = (out: string, text: string) => out.split(text).length - 1;

describe("DebatePanel", () => {
  it("offers to start when there is no result, saying what it costs and how long it takes", () => {
    const out = html();
    for (const text of [START_LABEL, AI_NEVER_CHANGES, "約 20 秒"]) expect(out).toContain(text);
  });

  it("shows a finished debate in the order a reader needs it", () => {
    const out = html({ debate: DEBATE_V3 });
    const order = [
      "規則結論：",
      "這檔在名單內，大盤還沒轉強",
      AI_NEVER_CHANGES,
      "辯論完成：同意規則結論（12/23 20:01，再看不用額度）",
      "裁判附註",
      "接下來留意",
      "空方最強理由（看壞或保留）",
      "多方最強理由（看好）",
      "看全部 4 條論點",
      "空方逐條論點",
      "多方逐條論點",
      SEE_CARD,
      DISCLAIMER,
    ];
    const at = order.map((text) => out.indexOf(text));
    expect(at.every((index) => index >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    expect(out).not.toContain(START_LABEL);
    expect(out).not.toMatch(/正方|反方|上面的規則/);
  });

  it("never puts the strongest counter-argument behind a fold", () => {
    const out = html({ debate: DEBATE_DONE });
    const before = out.slice(0, out.indexOf("空方最強理由"));
    expect(before).not.toContain("<details");
  });

  it("prints the strongest claim once and marks it in the list", () => {
    const out = plain(html({ debate: DEBATE_V3 }));
    expect(count(out, "大盤距季線 -6.4%")).toBe(1);
    expect(count(out, "最強理由")).toBe(2);
    expect(out).toContain("空方 1 最強 成立 論點在上面裁判：規則本身就不進場。");
  });

  it.each([
    ["agree", false],
    ["caution", true],
    ["disagree", true],
  ] as const)("on %s, the full list being open is %s", (view, open) => {
    const out = renderToStaticMarkup(<DebateResultView result={{ ...DEBATE_V3.result!, view }} />);
    expect(out).toContain(`<details class="pb-details pbd-all"${open ? ' open=""' : ""}>`);
  });

  it("counts every ruling in the fold's title", () => {
    expect(claimsTitle(DEBATE_V3.result!)).toBe("看全部 4 條論點（空方：1 條成立、1 條退回；多方：1 條成立、1 條薄弱）");
    const none = { claims: [], strongest: null, concede: null, note: null };
    expect(claimsTitle({ bull: none, bear: result.bear })).toBe("看全部 2 條論點（空方：1 條成立、1 條退回；多方沒有論點）");
  });

  it("folds a returned claim but keeps its reason and failed check to open", () => {
    const out = html({ debate: DEBATE_DONE });
    const from = out.indexOf("<details", out.indexOf("空方逐條論點"));
    const folded = out.slice(from, out.indexOf("</details>", from));
    for (const text of ["空方 2：", RETURNED, "股價已經跌破均線。", "收盤低於季線：不成立"]) expect(folded).toContain(text);
  });

  it("says so when a side has no claim left", () => {
    const empty = { claims: [], strongest: null, concede: null, note: null };
    const out = renderToStaticMarkup(<DebateResultView result={{ ...result, bear: empty }} />);
    expect(out).toContain(NO_CLAIM);
  });

  it("does not say that nothing passed the check when the judge adopted none of it", () => {
    const claims = result.bear.claims.map((claim) =>
      claim.status === "accepted" ? { ...claim, verdict: "rejected" as const } : claim,
    );
    const bear = { ...result.bear, claims, strongest: null };
    const out = renderToStaticMarkup(<DebateResultView result={{ ...result, bear }} />);
    expect(out).toContain(NONE_ADOPTED);
    expect(out).not.toContain(NO_CLAIM);
    const returned = { ...bear, claims: claims.filter((claim) => claim.status === "returned") };
    expect(renderToStaticMarkup(<DebateResultView result={{ ...result, bear: returned }} />)).toContain(NO_CLAIM);
  });

  it("keeps the judge's reason and adds why the program lowered the ruling", () => {
    const out = plain(html({ debate: DEBATE_V3 }));
    expect(out).toContain("裁判：與多方 1 重複，新聞本身沒有提供數字。程式調整：沒有引用支持這一方、又經過回測驗證的個股數據，程式判定最高只能算薄弱。");
  });

  it("offers to look again after it stopped waiting", () => {
    const out = html({ debate: DEBATE_RUNNING, timedOut: true });
    expect(out).toContain(TIMED_OUT);
    expect(out).toContain("再查一次");
  });

  it.each([
    [{ debate: { ...DEBATE_FAILED, error: null } }, NOT_FINISHED],
    [{ problem: { kind: "closed", message: "辯論功能尚未開放" } }, "辯論功能尚未開放。"],
    [{ problem: { kind: "llm", message: "LLM is not configured: x" } }, "LLM 尚未設定"],
    [{ problem: { kind: "checking", message: "斷線" } }, "正在確認辯論有沒有開始"],
    [{ problem: { kind: "other", message: "斷線" } }, "沒有送出：斷線"],
    [{ loadError: "斷線" }, "辯論結果讀取失敗：斷線"],
  ] as const)("has its own text for %o", (patch, text) => {
    expect(html(patch)).toContain(text);
  });

  it.each([
    ["quota", "今天全站的辯論次數已達上限，明天再試。"],
    ["unavailable", INSUFFICIENT],
  ] as const)("shows the server's own words for %s, with nothing added", (kind, message) => {
    expect(html({ problem: { kind, message } })).toContain(`role="alert">${message}</p>`);
  });

  it("lets the reader try again after a full quota, which may have reset since", () => {
    const button = (kind: "quota" | "closed") =>
      html({ problem: { kind, message: "明天再試。" } }).match(/<button[^>]*pbd-start[^>]*>/)?.[0];
    expect(button("quota")).toBeDefined();
    expect(button("quota")).not.toContain("disabled");
    expect(button("closed")).toContain("disabled");
  });

  it("does not claim that nothing was sent when it cannot know, and offers to look again", () => {
    const out = html({ problem: { kind: "unknown", message: "Failed to fetch" } });
    expect(out).toContain("還不確定辯論有沒有開始");
    expect(out).not.toContain("沒有送出");
    expect(out).toContain(">再查一次</button>");
  });

  it("leaves what happened to the quota to the server's reason", () => {
    const out = html({ debate: { ...DEBATE_FAILED, error: "辯論中斷了，可以重新啟動。" } });
    expect(out).toContain("辯論中斷了，可以重新啟動。");
    expect(out).not.toContain("退回");
    expect(out).toContain(START_LABEL);
  });

  it("has a status line that focus can move to when the start button goes away", () => {
    const out = html();
    expect(out).toContain('role="status" tabindex="-1"');
  });
});

describe("the rule conclusion", () => {
  it("comes from the card before there is a debate, and for one stored without it", () => {
    for (const debate of [null, DEBATE_DONE]) {
      const out = plain(html({ debate }, VERDICTS.wait));
      expect(out).toMatch(/^規則結論：◐等待這檔在名單內，大盤還沒轉強/);
    }
  });

  it("is the stored one when there is one", () => {
    const out = plain(html({ debate: DEBATE_V3 }, VERDICTS.enter));
    expect(out).toContain("規則結論：◐等待");
    expect(out).not.toContain("可進場");
  });

  it("is not something to agree with when the stock is not listed", () => {
    for (const out of [html({ debate: DEBATE_NOT_LISTED }), html({ debate: { ...DEBATE_DONE, result: { ...result, view: "agree" } } }, VERDICTS.notListed)]) {
      expect(out).toContain("規則對這檔沒有進場結論");
      expect(out).not.toContain("同意規則結論");
    }
  });

  it("can meet reservations on a stock that may be entered", () => {
    const out = html({ debate: DEBATE_ENTER_CAUTION });
    expect(out).toContain("可進場");
    expect(out).toContain('<strong class="pbd-view">有保留</strong>');
  });

  it("turns the start off when the data are incomplete, saying why", () => {
    const out = html({}, VERDICTS.insufficient);
    expect(out).toMatch(/<button[^>]*pbd-start[^>]*disabled=""/);
    expect(out).toContain(INSUFFICIENT);
    expect(html({}, VERDICTS.wait)).not.toContain('disabled=""');
  });
});

describe("an outdated debate", () => {
  it("says what changed and offers a new one, above the result", () => {
    const out = html({ debate: DEBATE_OUTDATED }, VERDICTS.enter);
    const order = ["當時的規則結論：", "這是 12/23 的辯論，之後有更新", ...DEBATE_OUTDATED.changes!, RESTART_LABEL, "同意當時的規則結論", "空方最強理由"];
    // The status line names the view too: look for it from the result on.
    const at = order.map((text) => out.indexOf(text, text.startsWith("同意") ? out.indexOf("裁判附註") : 0));
    expect(at.every((index) => index >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    expect(out).not.toContain("再看不用額度");
    // Today's conclusion is only in the list of changes, never shown as the debated one.
    expect(out).not.toContain("可進場</span>");
  });

  it("stays readable after a new run failed, with the reason", () => {
    const error = "辯論失敗，額度已退回。";
    const out = html({ debate: { ...DEBATE_OUTDATED, error } });
    for (const text of [`${RERUN_FAILED}${error}`, ...DEBATE_OUTDATED.changes!, "空方最強理由", RESTART_LABEL]) {
      expect(out).toContain(text);
    }
    expect(html({ debate: DEBATE_FAILED })).not.toContain(RERUN_FAILED);
  });

  it("does not say what the judge agreed with when the conclusion was not stored", () => {
    expect(viewLabel("agree", null, true)).toBe("裁判當時沒有提出異議");
    expect(viewLabel("agree", "wait", true)).toBe("同意當時的規則結論");
    const out = html({ debate: { ...DEBATE_OUTDATED_V2, result: { ...result, view: "agree" } } }, VERDICTS.notListed);
    expect(out).toContain("上次辯論：裁判當時沒有提出異議（");
    expect(out).not.toContain("同意當時的規則結論");
  });

  it("does not put today's conclusion on a debate that stored none", () => {
    const out = html({ debate: DEBATE_OUTDATED_V2 }, VERDICTS.wait);
    expect(out).not.toContain("規則結論：");
    expect(out).toContain(RESTART_LABEL);
  });
});

describe("while running", () => {
  it("shows the stage in words, without a start button", () => {
    const out = html({ debate: { ...DEBATE_RUNNING, stage: "checking" } });
    expect(out).toContain('role="status" tabindex="-1">查核引用（2/3）</p>');
    expect(out).not.toContain(START_LABEL);
  });

  it("shows both sides' checked claims before the judge has ruled", () => {
    const out = plain(html({ debate: DEBATE_PREVIEW }));
    for (const text of ["裁判中（3/3）", NOT_RULED, "空方論點（看壞或保留）", "多方論點（看好）", "空方 1", "大盤距季線 -6.4%", "多方 2"]) {
      expect(out).toContain(text);
    }
    for (const text of ["未裁定", "最強", "裁判附註"]) expect(out).not.toContain(text);
  });
});

describe("statusText", () => {
  const text = (patch: Partial<DebateControl>) => statusText(control(patch), patch.debate?.result?.rule?.status ?? null);
  it.each([
    [{ loaded: false }, "讀取辯論結果中…"],
    [{ sending: true }, "送出中…"],
    [{ debate: DEBATE_RUNNING }, "立論中（1/3），通常約 20 秒"],
    [{ debate: { ...DEBATE_RUNNING, stage: "checking" } }, "查核引用（2/3）"],
    [{ debate: { ...DEBATE_RUNNING, stage: "judging" } }, "裁判中（3/3）"],
    [{ debate: { ...DEBATE_RUNNING, stage: "judging" }, slow: true }, `裁判中（3/3）。${SLOWER}`],
    [{ debate: DEBATE_RUNNING, timedOut: true, slow: true }, TIMED_OUT],
    [{ debate: DEBATE_DONE }, "辯論完成：有保留（12/23 20:01，再看不用額度）"],
    [{ debate: DEBATE_OUTDATED }, "上次辯論：同意當時的規則結論（12/23 20:01 完成）"],
    [{ debate: DEBATE_FAILED }, NOT_FINISHED],
  ] as [Partial<DebateControl>, string][])("for %o", (patch, expected) => {
    expect(text(patch)).toBe(expected);
  });
});

describe("relabel", () => {
  const labels = new Map([["B1", "多方 1"], ["S1", "空方 1"], ["S2", "空方 2"]]);
  it.each([
    ["與B1重複", "與多方 1 重複"],
    ["與 S1 同屬大盤條件", "與空方 1 同屬大盤條件"],
    ["S1、S2 都看大盤", "空方 1、空方 2 都看大盤"],
    ["S1 S2", "空方 1 空方 2"],
    ["見 B1。", "見多方 1。"],
    ["B10、AB1、S1x、B3 與 MA60 不動", "B10、AB1、S1x、B3 與 MA60 不動"],
  ])("turns %s into %s", (text, expected) => {
    expect(relabel(text, labels)).toBe(expected);
  });

  it("covers the summary", () => {
    expect(plain(html({ debate: DEBATE_V3 }))).toContain("但多方 2 的新聞還沒有數字支持。");
  });
});

describe("a quoted headline", () => {
  const headline = "「示例電子新廠下月量產，法人看好明年出貨成長」";

  it("stays in the sentence, with a small button for its source", () => {
    const out = html({ debate: DEBATE_V3 });
    expect(out).toContain(`${headline}<span class="pbd-keep"><button type="button" class="pbd-source" aria-expanded="false">來源</button>`);
    expect(out).not.toContain(`>${headline}</button>`);
  });

  it("opens the same note as a number", () => {
    const out = renderToStaticMarkup(<DebateResultView result={DEBATE_V3.result!} defaultOpen="B2.text.1" />);
    for (const text of ['role="note"', "示例財經網", "2026-12-22"]) expect(out).toContain(text);
  });
});

describe("a text fact", () => {
  const summary = (text: string) => {
    const fact = {
      ...result.facts[0],
      id: "market.confirm_rule",
      value: text,
      text,
    };
    return renderToStaticMarkup(
      <DebateResultView
        result={{ ...result, summary: [{ text, fact_id: fact.id }, { text: "，目前還差一截。", fact_id: null }], facts: [fact] }}
      />,
    );
  };

  it("that is a whole sentence stays in the text around it", () => {
    const rule = "站上均線後，要連續 3 日收盤在均線上才轉為可進場";
    const out = summary(rule);
    // The comma after it stays beside the button, and is not printed twice.
    expect(out).toContain(
      `${rule}<span class="pbd-keep"><button type="button" class="pbd-source" aria-expanded="false">來源</button>，</span>`,
    );
    expect(out).toContain("<span>目前還差一截。</span>");
    expect(out).not.toContain(`>${rule}</button>`);
  });

  it("that is short stays a button", () => {
    expect(summary("空手")).toContain('class="pbd-num" aria-expanded="false">空手</button>');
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
    for (const text of ['aria-label="進出場"', "空方最強理由", "<summary>舊版策略研究紀錄</summary>", "舊版結論"]) {
      expect(out).toContain(text);
    }
    for (const text of ["你的關注方式", "重新分析", "追問策略"]) expect(out).not.toContain(text);
  });
});
