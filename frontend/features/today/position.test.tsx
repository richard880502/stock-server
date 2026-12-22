import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { MarketPosition } from "@/lib/api/market-position";
import { PositionBody } from "./position-card";
import { phaseLabel, positionSentence } from "./position-model";

const position = (over: Partial<MarketPosition> = {}): MarketPosition => ({
  market: "TW",
  latest_date: "2026-12-22",
  latest_close: 39500.4,
  history_sessions: 500,
  high: { close: 49822.55, date: "2026-10-06", distance_pct: -20.72 },
  low_since_high: { close: 36033.29, date: "2026-11-20", rebound_pct: 9.62 },
  averages: [
    { window: 20, value: 39000, distance_pct: 1.28 },
    { window: 60, value: 42992, distance_pct: -8.12 },
    { window: 120, value: null, distance_pct: null },
  ],
  phase: { direction: "down", start_date: "2026-10-06", start_close: 49822.55, change_pct: -20.72 },
  ...over,
});

describe("market position sentence", () => {
  it("decline: fall from the high and bounce from the low", () => {
    expect(positionSentence(position())).toBe(
      "下跌段：自 10/06 高點 49,823 回落 20.7%，自 11/20 低點反彈 9.6%。",
    );
  });
  it("advance that is still far below the high", () => {
    const up = position({ phase: { direction: "up", start_date: "2026-11-20", start_close: 36033.29, change_pct: 16.2 } });
    expect(positionSentence(up)).toBe(
      "跌深反彈：自 11/20 低點 36,033 上漲 16.2%，距 10/06 高點 49,823 仍低 20.7%。",
    );
  });
  it("at the high, an older year, and no history", () => {
    const top = position({
      high: { close: 39500.4, date: "2026-12-22", distance_pct: 0 },
      phase: { direction: "up", start_date: "2025-04-09", start_close: 17000, change_pct: 132.4 },
      averages: [{ window: 60, value: 38000, distance_pct: 3.95 }],
    });
    expect(positionSentence(top)).toBe("上漲段：自 2025/04/09 低點 17,000 上漲 132.4%，收在一年高點。");
    expect(positionSentence(position({ high: null, low_since_high: null, phase: null }))).toContain("還不夠");
    expect(positionSentence(position({ phase: null }))).toBe(
      "自 10/06 高點 49,823 回落 20.7%，自 11/20 低點反彈 9.6%。",
    );
  });
});

describe("market phase label", () => {
  const up = { direction: "up" as const, start_date: "2026-11-20", start_close: 36033.29, change_pct: 16.2 };
  const quarter = (distance: number | null) => [
    { window: 60, value: distance === null ? null : 40000, distance_pct: distance },
  ];

  it("calls a decline a decline", () => {
    expect(phaseLabel(position())).toBe("下跌段");
  });
  it("calls a bounce under the 60-day average a rebound, not an advance", () => {
    expect(phaseLabel(position({ phase: up }))).toBe("跌深反彈");
  });
  it("calls it an advance once the close is above the 60-day average", () => {
    expect(phaseLabel(position({ phase: up, averages: quarter(2.5) }))).toBe("上漲段");
  });
  it("calls a dip above the 60-day average a pullback", () => {
    expect(phaseLabel(position({ averages: quarter(4) }))).toBe("高檔回檔");
  });
  it("falls back to the plain direction without a 60-day average", () => {
    expect(phaseLabel(position({ phase: up, averages: quarter(null) }))).toBe("上漲段");
    expect(phaseLabel(position({ averages: [] }))).toBe("下跌段");
  });
  it("has no label without a phase", () => {
    expect(phaseLabel(position({ phase: null }))).toBeNull();
  });
});

describe("market position card", () => {
  it("shows the level, the sentence and the three averages", () => {
    const out = renderToStaticMarkup(<PositionBody position={position()} />);
    expect(out).toContain("39,500");
    expect(out).toContain("下跌段");
    expect(out).toContain("20 日線");
    expect(out).toContain("站上");
    expect(out).toContain("跌破");
    expect(out).toContain("−8.1%");
    expect(out).toContain("資料不足");
    expect(out).toContain("2026-12-22");
  });
  it("nothing collected yet: says so instead of showing zeros", () => {
    const empty = position({ latest_date: null, latest_close: null, high: null, phase: null });
    expect(renderToStaticMarkup(<PositionBody position={empty} />)).toContain("還在回補");
  });
});
