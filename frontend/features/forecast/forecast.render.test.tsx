import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ForecastReport } from "@/lib/api/types";
import { ForecastPanel, RangeResult } from "./forecast-panel";

// Median, expected return and hit rate get distinctive values so a leak is detectable.
const report: ForecastReport = {
  symbol: "2330.TW",
  model: "bootstrap",
  data_through: "2026-12-23",
  last_close: 100,
  expected_return: 0.0456,
  lookback: 120,
  horizon: 5,
  history: [
    { trading_date: "2026-12-22", close: 99 },
    { trading_date: "2026-12-23", close: 100 },
  ],
  points: [{ trading_date: "2026-12-30", median: 104.56, lower: 93, upper: 112 }],
  evaluation: {
    windows: 24,
    mae_pct: 0.0321,
    naive_mae_pct: 0.0299,
    direction_accuracy: 0.5417,
    interval_coverage: 0.7917,
  },
  warnings: [],
};

describe("volatility range page", () => {
  it("shows the range and its coverage, never a point forecast or hit rate", () => {
    const out = renderToStaticMarkup(<RangeResult report={report} />);
    expect(out).toContain("10–90% 範圍");
    expect(out).toContain("涵蓋率");
    expect(out).toContain("範圍偏上或偏下，只是反映觀察窗口內已經發生的漲跌");
    expect(out).toContain("79");
    for (const leak of ["104.56", "4.56", "54.17", "3.21", "中位", "命中", "預測"]) {
      expect(out).not.toContain(leak);
    }
    expect(out).not.toContain("驗證窗口偏少");
  });

  it("flags thin validation", () => {
    const thin = { ...report, evaluation: { ...report.evaluation, windows: 4 } };
    expect(renderToStaticMarkup(<RangeResult report={thin} />)).toContain("驗證窗口偏少");
  });

  it("offers no model choice", () => {
    const out = renderToStaticMarkup(<ForecastPanel symbol="2330.TW" asOf="2026-12-23" />);
    expect(out).not.toContain("Kronos");
    expect(out).not.toContain("預測");
    expect(out.match(/<select/g)).toHaveLength(2);
  });
});
