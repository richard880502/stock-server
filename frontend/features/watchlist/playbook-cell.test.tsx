import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { HoldingsResponse, PlaybookToday } from "@/lib/api/playbook";
import type { WatchlistItem } from "@/lib/api/types";

vi.mock("@/lib/api/session", () => ({ useSession: () => ({ user: { id: "u1" } }) }));

import { DISCLAIMER, HOLDING_EXIT, HOLDING_HOLD, HOLDING_WATCH, TODAY, TODAY_FIRST_RUN } from "@/features/playbook/fixtures";
import { PlaybookCell, playbookByStock, PlaybookFootnote, type WatchlistPlaybook } from "./playbook-cell";

const item = (symbol: string, full_analysis: WatchlistItem["full_analysis"] = "ready"): WatchlistItem => ({
  symbol,
  name: symbol,
  market: "TW",
  added_at: "2026-11-01T00:00:00Z",
  data_through: "2026-12-23",
  close: 100,
  day_change_pct: 0,
  flows_through: null,
  foreign_net_1d_lots: null,
  total_net_5d_lots: null,
  change_20d_pct: 0,
  full_analysis,
});

const holdings = (...items: [string, typeof HOLDING_HOLD | null][]): HoldingsResponse => ({
  items: items.map(([symbol, holding]) => ({
    symbol,
    name: symbol,
    entry_date: "2026-11-23",
    cost_price: null,
    holding,
    disclaimer: DISCLAIMER,
  })),
  disclaimer: DISCLAIMER,
});

const reload = () => {};
const playbook = (
  today: PlaybookToday | null = TODAY,
  held: HoldingsResponse | null = holdings(),
  error: { message: string } | null = null,
): WatchlistPlaybook => ({
  today: { data: today, error, reload },
  holdings: { data: held, error: null, reload },
  stocks: playbookByStock(today, held),
});

const cell = (symbol: string, state = playbook(), full?: WatchlistItem["full_analysis"]) =>
  renderToStaticMarkup(
    <table><tbody><tr>
      <PlaybookCell item={item(symbol, full)} info={state.stocks.get(symbol)} playbook={state} />
    </tr></tbody></table>,
  );

describe("playbookByStock", () => {
  it("joins both lists and the holdings by symbol", () => {
    const stocks = playbookByStock(TODAY, holdings(["2345.TW", HOLDING_HOLD], ["9999.TW", null]));
    expect(stocks.get("2383.TW")?.listed.map((row) => row.setup)).toEqual(["surprise", "chips"]);
    expect(stocks.get("2345.TW")?.holding?.symbol).toBe("2345.TW");
    expect(stocks.get("9999.TW")).toMatchObject({ listed: [] });
  });
});

describe("PlaybookCell", () => {
  it("shows the status and the rank on each list", () => {
    const out = cell("2383.TW");
    for (const text of ["等待", "營收驚奇 第 3 名", "強勢籌碼 第 6 名", "標記持有"]) expect(out).toContain(text);
    expect(out).not.toContain("分析準備中");
    expect(out).not.toContain("可完整分析");
  });

  it("words an unlisted stock neutrally", () => {
    const out = cell("1101.TW");
    expect(out).toContain("不在名單");
    expect(out).not.toMatch(/避開|不佳|不符|未符合|看壞/);
  });

  it.each([HOLDING_HOLD, HOLDING_WATCH, HOLDING_EXIT])("shows a holder's state: $status", (verdict) => {
    const out = cell("2383.TW", playbook(TODAY, holdings(["2383.TW", verdict])));
    expect(out).toContain({ hold: "續抱", watch: "留意", exit: "出場條件已觸發" }[verdict.status]);
    expect(out).toContain("已賣出");
    expect(out).not.toContain("標記持有 ");
    // The entry status does not sit beside a holding.
    expect(out).not.toContain("等待");
  });

  it("does not offer to mark an ETF, but lets a marked one go", () => {
    expect(cell("0050.TW")).not.toContain("標記持有");
    expect(cell("0050.TW", playbook(TODAY, holdings(["0050.TW", HOLDING_HOLD])))).toContain("已賣出");
  });

  it("keeps a holding without a verdict visible", () => {
    const out = cell("1101.TW", playbook(TODAY, holdings(["1101.TW", null])));
    expect(out).toContain("已標記持有");
    expect(out).toContain("已賣出");
    expect(out).not.toContain("不在名單");
  });

  it("still says when the stock's data is being prepared", () => {
    expect(cell("1101.TW", playbook(), "preparing")).toContain("分析準備中");
  });

  it("claims nothing before the answers arrive", () => {
    const loading = cell("2383.TW", playbook(null, null));
    expect(loading).toContain("讀取中");
    expect(loading).not.toContain("不在名單");
    expect(loading).not.toContain("標記持有");
    expect(cell("2383.TW", playbook(TODAY_FIRST_RUN))).toContain("第一次計算中");
    expect(cell("2383.TW", playbook(null, holdings(), { message: "x" }))).toContain("名單暫時無法取得");
  });
});

describe("PlaybookFootnote", () => {
  it("dates the column, carries the disclaimer and reports failures", () => {
    const out = renderToStaticMarkup(<PlaybookFootnote playbook={playbook()} />);
    expect(out).toContain("進出場依 12/23 收盤，名單依 12/18");
    expect(out).toContain(DISCLAIMER);
    const failed = renderToStaticMarkup(<PlaybookFootnote playbook={playbook(null, null, { message: "功能未開放" })} />);
    expect(failed).toContain("進出場名單無法取得：功能未開放");
    expect(failed).toContain("重試");
  });
});
