import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/components/watchlist-star", () => ({
  WatchlistStar: ({ symbol }: { symbol: string }) => createElement("span", { "data-star": symbol }),
}));

import { ENTRIES, META } from "./fixtures";
import { ResultCards, ResultsTable, type ResultsProps } from "./results";
import { RowDetail } from "./row-detail";
import {
  applySort,
  INITIAL_STATE,
  isAdjusted,
  resolveColumn,
  resolveEffective,
  restorePreset,
  type ScreenerState,
  selectPreset,
  setFlag,
  setRange,
  visibleColumns,
} from "./screener-model";

const props = (preset: string, overrides: Partial<ResultsProps> = {}): ResultsProps => {
  const effective = resolveEffective(selectPreset(INITIAL_STATE, preset), META);
  return {
    entries: ENTRIES,
    meta: META,
    columns: visibleColumns(effective).map((key) => resolveColumn(META, key)),
    conditions: [...Object.keys(effective.filters), ...effective.flags],
    sort: effective.sort,
    order: effective.order,
    expanded: new Set<string>(),
    refreshing: false,
    onToggle: () => {},
    onSort: () => {},
    ...overrides,
  };
};
const html = (node: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(node);

describe("ResultsTable", () => {
  it("renders every fixture row with table semantics and the preset's columns", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out).toContain("<table");
    expect(out.match(/<tr class="sc-row/g)).toHaveLength(ENTRIES.length);
    for (const label of ["資金流向", "法人 20 日合計買賣超", "外資連買賣", "融資 20 日增減"]) expect(out).toContain(label);
    expect(out).toContain("+12,345 張");
    expect(out).toContain("−50,210 張");
    expect(out).toContain("−12 日");
  });
  it("uses the short label for a header (full label as name) and falls back to the label without one", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out).toContain("<span>法人20日佔量</span>");
    expect(out).toContain('aria-label="法人 20 日買超佔成交量"');
    expect(out).toContain("<span>外資連買賣</span>"); // no short: label
    expect(out).not.toContain('aria-label="外資連買賣"');
  });
  it("marks only the sorted header with aria-sort", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out.match(/aria-sort="descending"/g)).toHaveLength(1);
    expect(out).toMatch(/aria-sort="descending"[^>]*class="sc-th-sortable[^"]*"|class="sc-th-sortable[^"]*"[^>]*aria-sort="descending"/);
    const flipped = html(createElement(ResultsTable, props("money_flow", { order: "asc" })));
    expect(flipped).toContain('aria-sort="ascending"');
  });
  it("shows missing values as — and never as 0, plus flags, the industry and a +n highlight chip", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out).toContain("處置");
    expect(out).toContain("注意");
    expect(out).toContain("電腦及週邊設備業");
    expect(out).toContain(">+1</button>"); // 台積電 has four highlights; folds after three
    expect(out.match(/class="sc-highlight-row/g)).toHaveLength(ENTRIES.filter((e) => e.highlights.length > 0).length);
    expect(out).not.toContain("sc-col-highlights"); // highlights are a sub-row, not a column
    expect(out).toContain("名稱股份有限公司"); // a long name is kept whole (cut by CSS ellipsis)
    const cheapRow = out.slice(out.indexOf("2412"), out.indexOf("2881"));
    expect(cheapRow).toContain("—");
    expect(cheapRow).not.toMatch(/>0 張</);
  });
  it("makes each stock a real link to its page", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out).toContain('href="/stock/6488.TWO"');
    expect(out).toContain('href="/stock/3008.TW"');
  });
  it("marks the sort value and leaves the composite to the detail", () => {
    const out = html(createElement(ResultsTable, props("money_flow")));
    expect(out).not.toContain("<span>多因子參考分</span>");
    expect(out.indexOf("<span>資金流向</span>")).toBeLessThan(out.indexOf("法人 20 日合計買賣超"));
    expect(out.match(/<td class="sc-col-lead"/g)).toHaveLength(ENTRIES.length);
    // sorting by another column marks it where it is: a second click there must reverse it
    const byStreak = html(createElement(ResultsTable, props("money_flow", { sort: "foreign_streak" })));
    const headers = (table: string) => [...table.matchAll(/<th [^>]*>.*?<\/th>/g)].map(([cell]) => cell.replace(/<[^>]*>|，.*/g, ""));
    expect(headers(byStreak)).toEqual(headers(out));
    expect(byStreak.match(/<td class="sc-col-lead"/g)).toHaveLength(ENTRIES.length);
    expect(byStreak).toMatch(/<th [^>]*class="[^"]*sc-col-lead"[^>]*><button[^>]*><span>外資連買賣/);
    expect(html(createElement(ResultsTable, props("balanced")))).toContain("<span>多因子參考分</span>");
  });
  it("renders the detail row for expanded symbols", () => {
    const out = html(createElement(ResultsTable, props("balanced", { expanded: new Set(["2330.TW"]) })));
    expect(out).toContain('id="sc-detail-2330.TW"');
    expect(out).toContain('href="/stock/2330.TW"');
    expect(out).toContain('href="/backtest?symbol=2330.TW"');
    expect(out).toContain("開啟個股頁");
    expect(out).toContain("策略回測");
    expect(out).toContain('aria-expanded="true"');
  });
});

describe("ResultCards", () => {
  it("shows the sort value first and three more preset columns per card", () => {
    const out = html(createElement(ResultCards, props("money_flow")));
    expect(out.match(/class="sc-card"/g)).toHaveLength(ENTRIES.length);
    expect(out).toContain("法人 20 日合計買賣超");
    expect(out).toContain("資金流向");
    expect(out).toContain(">法人20日佔量</dt>"); // the server's short label
    expect(out).toContain('title="法人 20 日買超佔成交量"'); // with the full label as tooltip
    expect(out).toContain("外資連買賣"); // the composite's old slot
    expect(out).not.toContain("投信連買賣"); // later columns are left to the detail
    expect(out).not.toContain(">多因子參考分</dt>");
    expect(out.match(/<dt/g)).toHaveLength(ENTRIES.length * 4);
    // cards have no headers to click, so the current sort value always comes first
    const byStreak = html(createElement(ResultCards, props("money_flow", { sort: "foreign_streak" })));
    expect(byStreak.indexOf("外資連買賣</dt>")).toBeLessThan(byStreak.indexOf("資金流向</dt>"));
  });
});

describe("RowDetail", () => {
  const detail = (index: number, preset = "money_flow") => {
    const { sort, conditions } = props(preset);
    return html(createElement(RowDetail, { entry: ENTRIES[index], meta: META, sort, conditions }));
  };
  /** What is visible before anything is unfolded. */
  const unfolded = (out: string) => out.replace(/<details[\s\S]*<\/details>/, "");
  it("lists the selection numbers first and keeps everything else folded", () => {
    const out = detail(0);
    const visible = unfolded(out);
    expect(visible).toContain("入選條件與排序");
    for (const label of ["資金流向", "法人 20 日買超佔成交量", "20 日均成交值"]) expect(visible).toContain(label);
    expect(visible).not.toContain("多因子參考分"); // it did not choose this stock
    expect(unfolded(detail(0, "balanced"))).toContain("多因子參考分");
    expect(visible).not.toContain("60 日最大回撤");
    expect(visible).not.toContain("投信連買 5 日");
    expect(out).not.toContain("<details open");
    for (const preset of META.presets) {
      const shown = unfolded(detail(0, preset.key)).match(/<dd/g)?.length ?? 0;
      expect(shown).toBeGreaterThan(0);
      expect(shown).toBeLessThanOrEqual(12);
    }
  });
  it("shows scores with their recipes and metrics grouped by the meta groups", () => {
    const out = detail(0);
    expect(out).toContain("因子分數");
    expect(out).toContain("<summary>計算方式</summary>");
    expect(out).toContain("法人 20 日買超佔成交量");
    expect(out).toContain(" · 30%");
    expect(out).toContain("<small>（越低越好）</small>");
    expect(out).toContain(" · 15%");
    expect(out).not.toContain("法人20日佔量"); // full labels stay in the detail panel
    expect(out.match(/>多因子參考分</g)).toHaveLength(1);
    for (const group of ["價格動能", "資金流向", "信用交易", "營收", "風險", "流動性"]) expect(out).toContain(group);
    expect(out).toContain("是"); // trend_aligned
    expect(out).toContain("910 億");
  });
  it("renders a stock without data: every missing score and metric is —", () => {
    const out = detail(5);
    expect(out).toContain("—");
    expect(out).not.toContain("NaN");
    expect(out).not.toContain("undefined");
  });
});

describe("isAdjusted", () => {
  const start = selectPreset(INITIAL_STATE, "money_flow");
  const effective = resolveEffective(start, META);
  it("is false for an untouched preset", () => {
    for (const preset of META.presets) expect(isAdjusted(selectPreset(INITIAL_STATE, preset.key), META)).toBe(false);
  });
  it("turns on for market, industry, threshold, flag, sort, search or 處置 changes and off when restored", () => {
    const changes: ScreenerState[] = [
      { ...start, market: "TW" },
      { ...start, industries: ["24"] },
      { ...start, q: "2330" },
      { ...start, includeRisk: true },
      applySort(start, "foreign_streak", "desc"),
      applySort(start, effective.sort, "asc"),
      setRange(start, effective, "avg_turnover_20d", { min: 1e8 }),
      setRange(start, effective, "inst_flow_ratio_20d", { min: null }),
      setFlag(start, effective, "trend_aligned", true),
    ];
    for (const changed of changes) {
      expect(isAdjusted(changed, META)).toBe(true);
      expect(isAdjusted(restorePreset(changed), META)).toBe(false);
    }
  });
  it("is false again when a value is put back by hand", () => {
    const raised = setRange(start, effective, "avg_turnover_20d", { min: 1e8 });
    const back = setRange(raised, resolveEffective(raised, META), "avg_turnover_20d", { min: 2e7 });
    expect(isAdjusted(back, META)).toBe(false);
    expect(isAdjusted(applySort(start, effective.sort, effective.order), META)).toBe(false);
  });
});
