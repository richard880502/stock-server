import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const url = vi.hoisted(() => ({ search: "" }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(url.search),
  useRouter: () => ({ push: () => {} }),
}));

import { RECORD, RULES, TODAY, TODAY_ENTER, TODAY_FIRST_RUN, TODAY_UNRANKED, ODDS, UNRANKED_NOTE } from "@/features/playbook/fixtures";
import type { RecordResponse, RulesResponse } from "@/lib/api/playbook";
import { ListView } from "./list-tab";
import { type PageState, parsePageState, playbookHref, PlaybookPage, recordQuery } from "./playbook-page";
import { RecordView } from "./record-tab";
import { RulesView } from "./rules-tab";

const stateOf = (query: string) => parsePageState(new URLSearchParams(query));
const stateFromHref = (state: PageState) => stateOf(playbookHref(state).split("?")[1]);

/** A win rate as a number: "每 100 次約 47 次賺" or "勝率…47%". */
const WIN_RATE = /每 100 次約|勝率[^。<]{0,8}\d+%/;

const record = (data: RecordResponse, state = stateOf("tab=record"), rules: RulesResponse | null = RULES) =>
  renderToStaticMarkup(<RecordView data={data} rules={rules} state={state} />);

describe("URL state", () => {
  it("keeps the tab and the filters through a round trip", () => {
    for (const query of [
      "tab=list&status=wait",
      "tab=record&rulebook=quarter_line_lists&version=1&setup=chips&book=blocked&state=void&page=3",
      "tab=rules",
    ]) {
      expect(stateFromHref(stateOf(query))).toEqual(stateOf(query));
    }
  });

  it("falls back to the list and no filters for unknown values", () => {
    expect(stateOf("tab=x&status=enterr&book=all&state=z&page=-2&version=abc")).toEqual(stateOf(""));
    expect(stateOf("").tab).toBe("list");
  });

  it("asks the record for the chosen page", () => {
    expect(recordQuery(stateOf("tab=record&page=3"))).toMatchObject({ limit: 50, offset: 100 });
  });

  it("marks the tab of the address as current", () => {
    url.search = "tab=rules";
    const out = renderToStaticMarkup(<PlaybookPage />);
    expect(out).toMatch(/aria-current="page"[^>]*>規則</);
    url.search = "";
    expect(renderToStaticMarkup(<PlaybookPage />)).toMatch(/aria-current="page"[^>]*>名單</);
  });
});

describe("list tab", () => {
  const list = (data: typeof TODAY, query = "tab=list") =>
    renderToStaticMarkup(<ListView data={data} state={stateOf(query)} />);

  it("is a watch list while the market rule is out", () => {
    const out = list(TODAY);
    expect(out).toContain("觀察名單");
    expect(out).toContain("兩份名單都上榜");
    expect(out).toContain("歷史勝率計算中");
    expect(out).toContain("掉出名單");
    expect(out).toContain(TODAY.disclaimer);
  });

  it("does not claim entry conditions are met when no stock passes", () => {
    const waiting = { ...TODAY, market: TODAY_ENTER.market };
    expect(list(waiting)).not.toContain("符合進場條件");
    expect(list(TODAY_ENTER)).toContain("符合進場條件");
  });

  it("filters by status", () => {
    expect(list(TODAY_ENTER, "tab=list&status=enter")).toContain("可進場（1 檔）");
    expect(list(TODAY_ENTER, "tab=list&status=avoid")).toContain("這個狀態目前沒有股票");
  });

  it("says why a list could not be made instead of calling it empty", () => {
    for (const query of ["tab=list", "tab=list&status=enter"]) {
      const out = list(TODAY_UNRANKED, query);
      expect(out.split(UNRANKED_NOTE)).toHaveLength(TODAY_UNRANKED.lists.length + 1);
      expect(out).not.toContain("沒有股票。");
    }
    const empty = { ...TODAY, lists: TODAY.lists.map((item) => ({ ...item, entries: [] })) };
    expect(list(empty)).toContain("目前的名單沒有股票。");
  });

  it("says the first computation is running", () => {
    expect(list(TODAY_FIRST_RUN)).toContain("第一次計算中");
  });
});

describe("record tab", () => {
  const summary = { ...RECORD.summaries[0], historical_odds: null };

  it("shows only counts below the threshold, with every outcome", () => {
    const out = record({ ...RECORD, summaries: [{ ...summary, void: 2 }] });
    for (const text of ["5 賺 7 賠", "未結束 4 筆", "未成交 1 筆", "作廢 2 筆"]) expect(out).toContain(text);
    expect(out).not.toMatch(WIN_RATE);
    // The same counts are not said twice.
    expect(out.split("已結束 12 筆")).toHaveLength(2);
  });

  it("says how the stocks the market kept out did", () => {
    const text = "大盤叫你等的 12 檔，後來平均 −1.0%。";
    expect(record({ ...RECORD, summaries: [{ ...summary, book: "blocked", comparison_text: text }] })).toContain(text);
  });

  it("puts the live record next to history once the backend gives it", () => {
    const out = record({
      ...RECORD,
      summaries: [{ ...summary, live_odds: ODDS, historical_odds: ODDS, comparison_text: "正常範圍內" }],
    });
    expect(out).toContain("實際成績");
    expect(out).toContain("歷史統計");
    expect(out).toContain("正常範圍內");
  });

  it("lists rulebook versions apart, retired ones included", () => {
    const retired = { ...RULES.rulebooks[0], version: 0, label: "舊版規則", status: "retired" as const };
    const out = record(
      { ...RECORD, summaries: [{ ...summary, version: 0 }, summary] },
      stateOf("tab=record"),
      { ...RULES, rulebooks: [retired, ...RULES.rulebooks] },
    );
    expect(out).toContain("已退役");
    expect(out.indexOf('aria-label="季線＋雙名單 v1"')).toBeLessThan(out.indexOf('aria-label="舊版規則"'));
  });

  it("lists unfilled trades with the rest", () => {
    const out = record(RECORD);
    expect(out).toContain("未成交");
    expect(out).toContain("掉出名單");
    expect(out).toContain("連續漲停買不到");
  });
});

describe("rules tab", () => {
  const out = renderToStaticMarkup(<RulesView data={RULES} />);

  it("compares every rulebook's record side by side", () => {
    for (const text of ["季線＋雙名單 v1｜營收驚奇", "營收公布後抱 60 日 v1｜營收驚奇", "最差一筆 −41%", "中位數"]) {
      expect(out).toContain(text);
    }
    expect(out).toContain("歷史勝率計算中");
  });

  it("says how long each rulebook holds, since records per trade depend on it", () => {
    expect(out).toContain("通常持有約 34 個交易日");
    expect(out).toContain("持有天數不同，每筆平均不能直接比大小");
  });

  it("gives the plain text, the dates and a way to the backtest page", () => {
    expect(out).toContain(RULES.rulebooks[0].plain_text[0]);
    expect(out).toContain("尚未啟用");
    expect(out).toContain('href="/backtest"');
  });
});
