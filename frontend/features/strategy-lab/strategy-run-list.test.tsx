import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { StrategyRunSummary } from "@/lib/api/strategy-lab-types";
import { formatRunTime, runTitle, StrategyRunList } from "./strategy-run-list";

/** A finished run with nothing special on it; each test overrides only what it reads. */
const run = (over: Partial<StrategyRunSummary> = {}): StrategyRunSummary => ({
  id: "run-1",
  created_at: "2026-12-06T09:05:00Z",
  status: "done",
  source: "ai",
  goal: "找法人連續買超的股票",
  name: null,
  level: null,
  headline: null,
  excess_return_pct: null,
  total_return_pct: null,
  ...over,
});

/** A goal long enough to be cut in the list. */
const LONG_GOAL = "找法人連續買超的股票，並且排除金融與不動產，只看市值前兩百大";

const render = (items: StrategyRunSummary[], selectedId: string | null = null): string =>
  renderToStaticMarkup(createElement(StrategyRunList, { items, selectedId, onSelect: () => {} }));

describe("StrategyRunList", () => {
  it("說还没有測試過任何策略", () => {
    const html = render([]);
    expect(html).toContain('class="note lab-history-empty"');
    expect(html).toContain("還沒有測試過任何策略。");
    expect(html).not.toContain("lab-history-item");
  });

  it("有名字時優先顯示名字，不顯示目標", () => {
    const html = render([run({ name: "動能名單", goal: LONG_GOAL })]);
    expect(html).toContain("動能名單");
    expect(html).not.toContain(LONG_GOAL);
  });

  it("目標太長時截成 24 字並加省略號", () => {
    const html = render([run({ goal: LONG_GOAL })]);
    expect(html).toContain(`${LONG_GOAL.slice(0, 24)}…`);
    expect(html).not.toContain(LONG_GOAL);
  });

  it("沒有名字與目標時顯示（未命名）", () => {
    const html = render([run({ name: null, goal: "" })]);
    expect(html).toContain("（未命名）");
    expect(runTitle(run({ name: null, goal: "   " }))).toBe("（未命名）");
  });

  it("有判定等級時顯示等級文字與語氣", () => {
    const pass = render([run({ level: "pass" })]);
    expect(pass).toContain("lab-badge lab-badge-good");
    expect(pass).toContain("通過");

    const fail = render([run({ level: "fail" })]);
    expect(fail).toContain("lab-badge lab-badge-bad");
    expect(fail).toContain("未通過");
  });

  it("沒有等級時顯示狀態徽章", () => {
    const html = render([run({ status: "running", level: null })]);
    expect(html).toContain("lab-badge lab-badge-muted");
    expect(html).toContain("回測中");
  });

  it("超額為正時用 tone-up", () => {
    const html = render([run({ excess_return_pct: 3.2 })]);
    expect(html).toContain("超額");
    expect(html).toContain("tone-up");
    expect(html).toContain("+3.20%");
  });

  it("超額為負時用 tone-down", () => {
    const html = render([run({ excess_return_pct: -1.5 })]);
    expect(html).toContain("tone-down");
    expect(html).toContain("-1.50%");
  });

  it("超額為零時用 tone-flat", () => {
    const html = render([run({ excess_return_pct: 0 })]);
    expect(html).toContain("tone-flat");
    expect(html).toContain("+0.00%");
  });

  it("沒有超額數字時不顯示超額", () => {
    const html = render([run({ excess_return_pct: null })]);
    expect(html).not.toContain("超額");
    expect(html).not.toContain("lab-history-excess");
  });

  it("只有被選取的項目標記 aria-current", () => {
    const html = render([run({ id: "a", name: "甲" }), run({ id: "b", name: "乙" })], "b");
    expect(html.match(/aria-current="true"/g)).toHaveLength(1);
    const index = html.indexOf("乙");
    expect(html.slice(0, index)).toContain('aria-current="true"');
    expect(html.slice(index)).not.toContain('aria-current="true"');
  });

  it("沒有選取時不標記 aria-current", () => {
    const html = render([run({ id: "a", name: "甲" })], null);
    expect(html).not.toContain("aria-current");
  });

  it("顯示台北時間的日期與時間", () => {
    const html = render([run({ created_at: "2026-12-06T09:05:00Z" })]);
    expect(html).toContain('dateTime="2026-12-06T09:05:00Z"');
    expect(html).toContain("12/06 17:05");
  });
});

describe("formatRunTime", () => {
  it("把 UTC 時間換成台北時間", () => {
    expect(formatRunTime("2026-12-06T09:05:00Z")).toBe("12/06 17:05");
  });

  it("無法解析的日期顯示破折號", () => {
    expect(formatRunTime("not a date")).toBe("—");
  });
});
