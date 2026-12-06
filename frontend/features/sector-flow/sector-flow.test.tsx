import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type {
  SectorFlowCell,
  SectorFlowDetail,
  SectorFlowGroup,
  SectorFlowHolderCoverage,
  SectorFlowOverview,
  SectorFlowWeekInfo,
} from "@/lib/api/sector-flow";
import {
  cellBackground,
  concentrationText,
  excludedText,
  holderDominanceText,
  cellLabel,
  cellText,
  cellTone,
  colourScale,
  colourValue,
  holderNote,
  holderText,
  ruleLines,
  streakLabel,
  weekTitle,
} from "./sector-flow-model";
import { FlowDetailBody, FlowGrid, FlowLists } from "./sector-flow-parts";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);

const week = (
  start: string,
  last: string,
  partial = false,
  sessions = 5,
  short = false,
): SectorFlowWeekInfo => ({
  week_start: start,
  last_session: last,
  sessions,
  expected_sessions: partial ? 5 : sessions,
  partial,
  short,
  market_turnover_value: 1e11,
  unclassified_share: 0.02,
});
const WEEKS = [week("2026-11-16", "2026-11-20"), week("2026-11-23", "2026-11-27"), week("2026-11-30", "2026-12-02", true, 3)];

const cell = (start: string, over: Partial<SectorFlowCell> = {}): SectorFlowCell => ({
  week_start: start,
  stock_count: 10,
  turnover_value: 1e10,
  turnover_share: 0.1,
  turnover_share_change: 0.01,
  foreign_net_value: 2e8,
  trust_net_value: 1e8,
  dealer_net_value: 0,
  total_net_value: 3e8,
  flow_coverage: 1,
  net_share_of_turnover: 0.03,
  return_equal_pct: 1.5,
  return_weighted_pct: 1.2,
  ...over,
});

const group = (code: string, name: string, over: Partial<SectorFlowGroup> = {}): SectorFlowGroup => ({
  code,
  name,
  stock_count: 10,
  cells: WEEKS.map((w) => cell(w.week_start)),
  known_weeks: 2,
  buy_weeks: 2,
  sell_weeks: 0,
  streak: 2,
  cumulative_net_value: 6e8,
  cumulative_net_share: 0.03,
  share_change: 0.01,
  run_up_pct: 3,
  score: 1,
  rank: 1,
  signal: "accumulating",
  large_holder_change_pts: 0.5,
  large_holder_stocks: 8,
  large_holder_top_symbol: null,
  large_holder_top_name: null,
  large_holder_top_share: null,
  top_stock_symbol: "2330.TW",
  top_stock_name: "台積電",
  top_stock_share: 0.3,
  concentrated: false,
  ...over,
});

const READY: SectorFlowHolderCoverage = {
  weeks_available: 2,
  weeks_needed: 2,
  first_date: "2026-11-20",
  last_date: "2026-11-27",
  ready: true,
};
const WAITING: SectorFlowHolderCoverage = { ...READY, weeks_available: 1, first_date: "2026-11-27", ready: false };
const RULES = {
  min_weeks: 4,
  streak_ratio: 0.6,
  run_up_limit_pct: 10,
  list_size: 5,
  min_coverage: 0.95,
  short_week_sessions: 3,
  concentration_share: 0.5,
  min_stocks: 3,
};

const overview = (holders = READY): SectorFlowOverview => ({
  as_of: null,
  weeks_requested: 3,
  data_through: "2026-12-02",
  classification_date: "2026-12-01",
  classification_ready: true,
  backfill_pending: false,
  weeks: WEEKS,
  groups: [
    group("24", "半導體業"),
    group("14", "建材營造", {
      streak: -3,
      buy_weeks: 0,
      sell_weeks: 3,
      score: -1,
      rank: 2,
      signal: "distributing",
      cumulative_net_value: -4e8,
      large_holder_change_pts: -2,
      cells: WEEKS.map((w) =>
        cell(w.week_start, { total_net_value: -1e8, net_share_of_turnover: -0.04, return_equal_pct: -2 }),
      ),
    }),
    group("01", "水泥工業", { score: null, rank: null, signal: null, large_holder_change_pts: null }),
  ],
  inflow_codes: ["24"],
  outflow_codes: ["14"],
  holders,
  rules: RULES,
});

describe("cell colours and text", () => {
  it("red for buying, green for selling, deeper with size, none when unpublished", () => {
    const scale = 4;
    expect(cellBackground(cellTone(4, scale))).toContain("var(--up)");
    expect(cellBackground(cellTone(-2, scale))).toContain("var(--down)");
    expect(cellBackground(cellTone(0, scale))).toBeUndefined();
    expect(cellBackground(cellTone(null, scale))).toBeUndefined();
    const strong = cellBackground(cellTone(8, scale));
    const weak = cellBackground(cellTone(0.4, scale));
    expect(strong).toContain("65%");
    expect(weak).not.toBe(strong);
  });

  it("the colour scale ignores a single outlier cell (90th percentile)", () => {
    const cells = Array.from({ length: 20 }, (_, i) =>
      cell("2026-11-16", { net_share_of_turnover: i === 19 ? 0.9 : 0.01 * (i % 5) }),
    );
    const scale = colourScale([group("x", "測試", { cells })], "net_share");
    expect(scale).toBeLessThan(10);
  });

  it("the turnover-share metric colours by change but prints the share", () => {
    const c = cell("2026-11-16", { turnover_share: 0.123, turnover_share_change: -0.004 });
    expect(cellText(c, "turnover_share")).toBe("12.3%");
    expect(colourValue(c, "turnover_share")).toBeCloseTo(-0.4);
    expect(cellText(c, "net_share")).toBe("+3.0%");
    expect(cellText(c, "return")).toBe("+1.5%");
  });

  it("a missing report reads as a dash, an empty week as blank", () => {
    expect(cellText(cell("a", { net_share_of_turnover: null }), "net_share")).toBe("—");
    expect(cellText(cell("a", { stock_count: 0 }), "net_share")).toBe("");
  });

  it("the text alternative carries every number and the week state", () => {
    const label = cellLabel(group("24", "半導體業"), cell("2026-11-30"), WEEKS[2]);
    expect(label).toContain("半導體業");
    expect(label).toContain("尚未結束或資料未齊");
    expect(label).toContain("法人買賣超 +3.0 億");
    expect(label).toContain("占成交 +3.0%");
    expect(label).toContain("成交比重 10.0%");
    expect(weekTitle(WEEKS[0])).toBe("11/16–11/20，5 個交易日");
  });
});

describe("coverage, short weeks and concentration", () => {
  it("a cell whose institutional report is incomplete reads as no data, with the reason", () => {
    const unknown = cell("2026-11-23", {
      total_net_value: null,
      foreign_net_value: null,
      net_share_of_turnover: null,
      flow_coverage: 0.5,
    });
    expect(cellText(unknown, "net_share")).toBe("—");
    expect(cellBackground(cellTone(colourValue(unknown, "net_share"), 4))).toBeUndefined();
    const label = cellLabel(group("14", "建材營造"), unknown, WEEKS[1]);
    expect(label).toContain("資料不完整");
    expect(label).toContain("50%");
    expect(label).not.toContain("法人買賣超 +");
  });

  it("a short week and an unfinished week are marked in the header", () => {
    const data = overview();
    data.weeks = [
      week("2026-11-16", "2026-11-18", false, 2, true),
      WEEKS[1],
      WEEKS[2],
    ];
    const out = html(<FlowGrid data={data} metric="net_share" selected={null} onSelect={() => {}} />);
    expect(out).toContain("短週");
    expect(out).toContain("未完整");
    expect(weekTitle(data.weeks[0])).toContain("交易日較少");
  });

  it("names a dominating stock from 50% up, and says why a group is not ranked in a list", () => {
    const big = group("24", "半導體業", { top_stock_share: 0.62, concentrated: true, signal: null });
    expect(concentrationText(big)).toBe("其中 台積電 占 62%");
    expect(excludedText(big, RULES)).toBe("買賣超集中在單一個股，不列入排行");
    expect(concentrationText(group("24", "半導體業", { top_stock_share: 0.49 }))).toBeNull();
    expect(excludedText(group("37", "小族群", { concentrated: true, stock_count: 2 }), RULES)).toBe(
      "僅 2 檔，不列入排行",
    );
    expect(excludedText(group("24", "半導體業"), RULES)).toBeNull();
    const out = html(
      <FlowGrid data={{ ...overview(), groups: [big] }} metric="net_share" selected={null} onSelect={() => {}} />,
    );
    expect(out).toContain("其中 台積電 占 62%");
    expect(out).not.toContain("悄悄布局");
  });

  it("says which stock dominates the large-holder change", () => {
    const g = group("24", "半導體業", {
      large_holder_top_name: "台積電",
      large_holder_top_share: 0.9,
    });
    expect(holderDominanceText(g)).toBe("主要來自 台積電（90%）");
    expect(holderDominanceText(group("24", "半導體業"))).toBeNull();
  });

  it("the rules mention coverage, short weeks and concentration", () => {
    const rules = ruleLines(RULES).join("\n");
    expect(rules).toContain("95%");
    expect(rules).toContain("交易日少於 3 天");
    expect(rules).toContain("50%");
  });
});

describe("wording", () => {
  it("streaks and rules are stated in plain words with the thresholds", () => {
    expect(streakLabel(3)).toBe("連續買超 3 週");
    expect(streakLabel(-2)).toBe("連續賣超 2 週");
    expect(streakLabel(0)).toBe("最近完整週持平或無資料");
    const rules = ruleLines(RULES).join("\n");
    expect(rules).toContain("至少有 4 週");
    expect(rules).toContain("60%");
    expect(rules).toContain("10%");
  });

  it("large holders say 'accumulating' instead of showing zeros while history is short", () => {
    expect(holderText(group("24", "半導體業"), WAITING)).toBe("累積中");
    expect(holderNote(WAITING)).toContain("目前只有 1 週");
    expect(holderText(group("24", "半導體業"), READY)).toBe("+0.50 點");
    expect(holderText(group("01", "水泥", { large_holder_change_pts: null }), READY)).toBe("—");
  });
});

describe("heat-map grid", () => {
  it("rows follow the given order, one cell per week, the running week marked", () => {
    const out = html(<FlowGrid data={overview()} metric="net_share" selected={null} onSelect={() => {}} />);
    expect(out.indexOf("半導體業")).toBeLessThan(out.indexOf("建材營造"));
    expect(out.indexOf("建材營造")).toBeLessThan(out.indexOf("水泥工業"));
    expect(out.match(/class="flow-cell/g)?.length).toBe(9);
    expect(out).toContain("未完整");
    expect(out).toContain("族群依 2026-12-01 的產業分類，過去的週也用同一份分類");
    expect(out).toContain("var(--up)");
    expect(out).toContain("var(--down)");
    expect(out).toContain('role="region"');
  });

  it("every cell has a text alternative", () => {
    const out = html(<FlowGrid data={overview()} metric="net_share" selected={null} onSelect={() => {}} />);
    expect(out.match(/class="sr-only">[^<]*法人買賣超/g)?.length).toBe(9);
    expect(out).toContain("顏色說明");
  });

  it("states that large-holder history is still accumulating", () => {
    const out = html(<FlowGrid data={overview(WAITING)} metric="net_share" selected={null} onSelect={() => {}} />);
    expect(out).toContain("累積中");
    expect(out).not.toContain("+0.50 點");
  });

  it("the metric switches the printed numbers", () => {
    const share = html(<FlowGrid data={overview()} metric="turnover_share" selected={null} onSelect={() => {}} />);
    expect(share).toContain("10.0%");
    const ret = html(<FlowGrid data={overview()} metric="return" selected={null} onSelect={() => {}} />);
    expect(ret).toContain("−2.0%");
  });
});

describe("ranked lists", () => {
  it("shows both lists and the rule", () => {
    const out = html(<FlowLists data={overview()} selected={null} onSelect={() => {}} />);
    expect(out).toContain("資金持續流入");
    expect(out).toContain("資金持續流出");
    expect(out).toContain("連續買超 2 週");
    expect(out).toContain("連續賣超 3 週");
    expect(out).toContain("悄悄布局");
    expect(out).toContain("出貨跡象");
    expect(out).toContain("排名怎麼算");
  });

  it("an empty list says so", () => {
    const data = { ...overview(), inflow_codes: [], outflow_codes: [] };
    expect(html(<FlowLists data={data} selected={null} onSelect={() => {}} />)).toContain("目前沒有族群連續多週被法人買超");
  });
});

describe("drill-down", () => {
  const detail = (): SectorFlowDetail => ({
    as_of: null,
    weeks_requested: 3,
    data_through: "2026-12-02",
    classification_date: "2026-12-01",
    backfill_pending: false,
    weeks: WEEKS,
    group: group("24", "半導體業"),
    top_buyers: [
      {
        symbol: "2330.TW",
        name: "台積電",
        market: "TW",
        close: 1000,
        net_value: 5e8,
        net_share_of_turnover: 0.02,
        window_return_pct: 4,
        turnover_value: 1e10,
      },
    ],
    top_sellers: [],
    holders: READY,
    rules: RULES,
  });

  it("lists the weekly series and links stocks to their page", () => {
    const out = html(<FlowDetailBody detail={detail()} />);
    expect(out).toContain('href="/stock/2330.TW"');
    expect(out).toContain("台積電");
    expect(out).toContain("未完整");
    expect(out).toContain("外資（億）");
    expect(out).toContain("+3.0");
    expect(out).toContain("這段期間沒有");
  });

  it("an unknown group is an empty state", () => {
    expect(html(<FlowDetailBody detail={{ ...detail(), group: null }} />)).toContain("沒有這個族群的資料");
  });
});
