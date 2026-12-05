import { describe, expect, it } from "vitest";
import {
  barShares,
  bucketLabel,
  bucketSide,
  drawdownText,
  extremeLabels,
  factorText,
  moneyText,
  pctText,
  rateText,
} from "./performance-math";

describe("performance formatting", () => {
  it("signs percentages with a true minus and shows null as a dash", () => {
    expect(pctText(2.345)).toBe("+2.35%");
    expect(pctText(-1.2)).toBe("−1.20%");
    expect(pctText(null)).toBe("—");
    expect(rateText(0.4)).toBe("40%");
    expect(moneyText(-1150)).toBe("−1,150");
    expect(factorText(null, true)).toBe("沒有虧損");
    expect(factorText(0.6522)).toBe("0.65");
  });

  it("labels histogram buckets, open ends included", () => {
    expect(bucketLabel({ lo: null, hi: -20, count: 0 })).toBe("<−20%");
    expect(bucketLabel({ lo: -1, hi: 0, count: 0 })).toBe("−1~0%");
    expect(bucketLabel({ lo: 0, hi: 1, count: 0 })).toBe("0~1%");
    expect(bucketLabel({ lo: 20, hi: null, count: 0 })).toBe("≥20%");
  });

  it("keeps exactly-zero trades in a neutral bucket and names the extremes honestly", () => {
    expect(bucketSide({ lo: 0, hi: 0, count: 1 })).toBe("flat");
    expect(bucketLabel({ lo: 0, hi: 0, count: 1 })).toBe("持平");
    expect(extremeLabels({ pnl: 500 }, { pnl: 100 })).toEqual({ best: "最賺的一筆", worst: "賺最少的一筆" });
    expect(extremeLabels({ pnl: -100 }, { pnl: -900 })).toEqual({ best: "虧最少的一筆", worst: "最賠的一筆" });
    expect(extremeLabels({ pnl: 500 }, { pnl: -900 })).toEqual({ best: "最賺的一筆", worst: "最賠的一筆" });
  });

  it("puts the bucket that holds zero on the gain side", () => {
    expect(bucketSide({ lo: -1, hi: 0, count: 1 })).toBe("down");
    expect(bucketSide({ lo: 0, hi: 1, count: 1 })).toBe("up");
    expect(bucketSide({ lo: null, hi: -20, count: 1 })).toBe("down");
    expect(bucketSide({ lo: 20, hi: null, count: 1 })).toBe("up");
  });

  it("scales bars to the tallest bucket and survives an empty histogram", () => {
    const b = (count: number) => ({ lo: 0, hi: 1, count });
    expect(barShares([b(1), b(4), b(2)])).toEqual([0.25, 1, 0.5]);
    expect(barShares([b(0), b(0)])).toEqual([0, 0]);
  });

  it("describes a drawdown in one line", () => {
    const base = { depth_pct: -10, peak_date: "2026-01-02", trough_date: "2026-02-03", current_pct: -4 };
    expect(drawdownText({ ...base, recovered: false, recovered_date: null })).toContain("尚未回到高點");
    expect(drawdownText({ ...base, recovered: true, recovered_date: "2026-03-01" })).toContain("2026-03-01 已回到高點");
    expect(drawdownText({ ...base, depth_pct: 0, recovered: true, recovered_date: null })).toBe("期間內沒有回落");
    expect(drawdownText(null)).toBe("—");
  });
});
