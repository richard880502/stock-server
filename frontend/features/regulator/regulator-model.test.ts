import { describe, expect, it } from "vitest";
import type { RegulatorDailyCounts } from "@/lib/api/regulator";
import { countsLine, coverageNote, kindLabel, recentTotal, shortDate } from "./regulator-model";

const day = (date: string, press: number, penalty: number) => ({
  date,
  press,
  announcement: 0,
  penalty,
  interpretation: 0,
  total: press + penalty,
});

const daily: RegulatorDailyCounts = {
  as_of: "2026-12-04",
  start: "2026-11-28",
  end: "2026-12-04",
  days: [
    day("2026-11-28", 9, 9), // older than the 7-day line below when more days exist
    day("2026-11-29", 0, 0),
    day("2026-11-30", 2, 0),
    day("2026-12-01", 1, 1),
    day("2026-12-02", 0, 0),
    day("2026-12-03", 3, 0),
    day("2026-12-04", 1, 0),
  ],
  totals: {},
};

describe("regulator model", () => {
  it("names the four kinds and falls back for an unknown one", () => {
    expect(kindLabel("press")).toBe("新聞稿");
    expect(kindLabel("announcement")).toBe("重要公告");
    expect(kindLabel("penalty")).toBe("裁罰");
    expect(kindLabel("interpretation")).toBe("法令函釋");
    expect(kindLabel("draft", "法規草案")).toBe("法規草案");
    expect(kindLabel("draft")).toBe("公告");
  });

  it("formats dates and leaves the odd value alone", () => {
    expect(shortDate("2026-12-04")).toBe("12/04");
    expect(shortDate("tomorrow")).toBe("tomorrow");
    expect(shortDate(null)).toBe("—");
  });

  it("sums the last days per kind", () => {
    expect(countsLine(daily)).toBe("近 7 日：新聞稿 16・重要公告 0・裁罰 10・法令函釋 0");
    expect(countsLine(daily, 6)).toBe("近 6 日：新聞稿 7・重要公告 0・裁罰 1・法令函釋 0");
    expect(recentTotal(daily, 6)).toBe(8);
    expect(countsLine({ ...daily, days: [] })).toBeNull();
    expect(countsLine(null)).toBeNull();
  });

  it("says where the history starts", () => {
    expect(coverageNote("2026-12-04")).toContain("2026-12-04 起收錄");
    expect(coverageNote(null)).toBeNull();
  });
});
