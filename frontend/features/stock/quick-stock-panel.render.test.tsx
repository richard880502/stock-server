import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("./use-stock-overview", () => ({
  useStockOverview: () => ({
    data: {
      symbol: "6488.TWO",
      name: "環球晶",
      market: "TWO",
      kind: "stock",
      data_through: "2026-12-23",
      full_analysis: "preparing",
      days: [],
      summary: {
        last_close: 543,
        day_change_pct: 1.2,
        return_5d_pct: null,
        return_20d_pct: null,
        foreign_net_5d_lots: null,
        total_net_5d_lots: null,
        avg_volume_20d_lots: null,
        flows_through: null,
      },
    },
    error: null,
  }),
}));
vi.mock("./analysis-status", () => ({ AnalysisStatus: () => <div data-testid="status" /> }));

import { QuickStockPanel } from "./quick-stock-panel";

describe("QuickStockPanel inside the stock page", () => {
  it("leaves the code, name and price to the page header", () => {
    const out = renderToStaticMarkup(
      <QuickStockPanel symbol="6488.TWO" syncWait={null} signalLoading={false} onCancelSync={() => {}} onReload={() => {}} />,
    );
    expect(out).not.toContain("<h1");
    expect(out).not.toContain("環球晶");
    expect(out).not.toContain("543");
    expect(out).toContain('data-testid="status"');
    expect(out).toContain("20 日均量");
  });
});
