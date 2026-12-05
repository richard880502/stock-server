import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { HoldingsReview, ReviewPosition } from "@/lib/api/paper-review";
import { ReviewView } from "./holdings-review";
import { levelsText, shortDate, sortPositions, splitPositions } from "./review-math";

const position = (over: Partial<ReviewPosition>): ReviewPosition => ({
  symbol: "2330.TW",
  name: "台積電",
  shares: 1000,
  lots: 1,
  odd_shares: 0,
  avg_cost: 2540,
  close: 2260,
  close_date: "2026-12-04",
  market_value: 2_260_000,
  unrealized_pnl: -283_619,
  unrealized_pct: -11.15,
  weight_pct: 7.67,
  opened_on: "2026-10-12",
  stop_loss: null,
  take_profit: null,
  stop_distance_pct: null,
  target_distance_pct: null,
  signal: null,
  severity: null,
  alerts: [],
  link: "/stock/2330.TW",
  ...over,
});

const HIT = position({
  symbol: "2454.TW",
  name: "聯發科",
  severity: "action",
  stop_loss: 3927,
  stop_distance_pct: 2.0,
  alerts: [
    { kind: "stop_loss", severity: "action", message: "收盤價 3,850 已跌到停損價 3,927 以下，請決定要不要出場。", link: "/stock/2454.TW" },
    { kind: "no_stop", severity: "info", message: "這筆持股沒有設定停損價。", link: "/stock/2454.TW" },
  ],
});
const NEAR = position({
  severity: "watch",
  stop_loss: 2214.8,
  stop_distance_pct: -2.0,
  alerts: [{ kind: "stop_loss", severity: "watch", message: "只比停損價高 2.0%，快碰到停損了。", link: "/stock/2330.TW" }],
});
const INFO = position({
  symbol: "2887.TW",
  name: "台新新光金",
  severity: "info",
  weight_pct: 5.67,
  alerts: [{ kind: "no_stop", severity: "info", message: "這筆持股沒有設定停損價。", link: "/stock/2887.TW" }],
});
const QUIET = position({ symbol: "1101.TW", name: "台泥", weight_pct: 1.2 });

const REVIEW: HoldingsReview = {
  account_id: "a1",
  as_of: "2026-12-04",
  requested_as_of: null,
  equity: 30_000_000,
  cash: 450_154,
  summary: { positions: 4, action: 1, watch: 1, info: 1, quiet: 1, text: "共 4 檔持股：1 檔需要處理、1 檔要留意。" },
  positions: [INFO, NEAR, QUIET, HIT],
  thresholds: {
    near_band_pct: 3,
    concentration_watch_pct: 30,
    concentration_action_pct: 50,
    ex_date_sessions: 10,
    ex_date_watch_sessions: 2,
    flow_short_sessions: 5,
    flow_long_sessions: 20,
  },
  notes: ["法人說明會沒有公開的結構化資料來源，本系統未收錄，所以不會提醒。"],
};

describe("review math", () => {
  it("sorts by severity, then weight", () => {
    expect(sortPositions(REVIEW.positions).map((p) => p.symbol)).toEqual(["2454.TW", "2330.TW", "2887.TW", "1101.TW"]);
  });
  it("splits the attention list from the rest", () => {
    const { attention, rest } = splitPositions(REVIEW.positions);
    expect(attention.map((p) => p.symbol)).toEqual(["2454.TW", "2330.TW"]);
    expect(rest.map((p) => p.symbol)).toEqual(["2887.TW", "1101.TW"]);
  });
  it("formats dates and level distances", () => {
    expect(shortDate("2026-12-04")).toBe("12/04");
    expect(levelsText(NEAR)).toBe("停損距現價 −2.0%");
    expect(levelsText({ stop_distance_pct: -1, target_distance_pct: 22.4 })).toBe("停損距現價 −1.0% · 目標距現價 +22.4%");
    expect(levelsText(QUIET)).toBeNull();
  });
});

describe("review view", () => {
  const markup = renderToStaticMarkup(<ReviewView review={REVIEW} />);

  it("shows the summary line and the most urgent holding first", () => {
    expect(markup).toContain("共 4 檔持股：1 檔需要處理、1 檔要留意。");
    expect(markup.indexOf("聯發科")).toBeLessThan(markup.indexOf("台積電"));
  });
  it("labels each alert with its severity and links to the stock page", () => {
    expect(markup).toContain("需要處理");
    expect(markup).toContain("留意");
    expect(markup).toMatch(/<a [^>]*href="\/stock\/2454\.TW"[^>]*>收盤價 3,850/);
  });
  it("folds holdings without anything to do under a details element", () => {
    expect(markup).toContain("<details");
    expect(markup).toContain("另外 2 檔沒有要處理的事項");
    expect(markup).toContain("台新新光金");
  });
  it("prints the data notes", () => {
    expect(markup).toContain("法人說明會");
  });
});
