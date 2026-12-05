import { describe, expect, it } from "vitest";
import type { GroupPrice, PriceWindow } from "@/lib/api/timeline";
import {
  basisNote,
  COLLAPSED_GROUPS,
  formatMoment,
  formatSession,
  formatSpan,
  leadSentence,
  medianSentence,
  moreStep,
  MORE_STEP,
  priceLines,
  visibleGroups,
} from "./timeline-model";
import { entry } from "./fixtures";

const window = (overrides: Partial<PriceWindow> = {}): PriceWindow => ({
  stock_pct: 1.5,
  market_pct: 0.5,
  excess_pct: 1.0,
  sessions: 5,
  expected: 5,
  ...overrides,
});

const price = (overrides: Partial<GroupPrice> = {}): GroupPrice => ({
  session: "2026-12-04",
  closed: false,
  session_return_pct: 2.5,
  market_session_pct: -0.4,
  before: window({ stock_pct: -1, excess_pct: -2, sessions: 3, expected: 3 }),
  after: window(),
  ...overrides,
});

describe("times", () => {
  it("shows Taipei wall time whatever the viewer's zone", () => {
    expect(formatMoment("2026-12-03T09:44:00Z")).toBe("12/03 17:44");
    expect(formatMoment("2026-12-03T16:30:00Z")).toBe("12/04 00:30");
    expect(formatMoment(null)).toBe("—");
    expect(formatMoment("not a date")).toBe("—");
  });

  it("shortens a session date", () => {
    expect(formatSession("2026-12-04")).toBe("12/04");
    expect(formatSession(undefined)).toBe("—");
  });

  it("says spans the way people do", () => {
    expect(formatSpan(0.4)).toBe("不到 1 小時");
    expect(formatSpan(30)).toBe("30 小時");
    expect(formatSpan(-24.5)).toBe("24.5 小時");
    expect(formatSpan(72)).toBe("3 天");
    expect(formatSpan(60)).toBe("2.5 天");
  });
});

describe("lead wording", () => {
  it("names who was first and by how much", () => {
    expect(leadSentence({ label: "media_first", lead_hours: 30, approximate: false })).toBe("第一則連結到的報導早於公告 30 小時");
    expect(leadSentence({ label: "official_first", lead_hours: -24.5, approximate: false })).toBe("第一則連結到的報導晚於公告 24.5 小時");
    expect(leadSentence({ label: "simultaneous", lead_hours: 0.2, approximate: false })).toBe("報導與公告相差一小時內");
    expect(leadSentence({ label: "media_first", lead_hours: 30, approximate: true })).toBe("第一則連結到的報導早於公告 約30 小時");
    expect(leadSentence({ label: null, lead_hours: null, approximate: false })).toBeNull();
    // a reply to a press report and a date-only same-day report have no lead to state
    expect(leadSentence({ label: "clarification", lead_hours: 13, approximate: false })).toContain("回應媒體報導");
    expect(leadSentence({ label: "same_day", lead_hours: null, approximate: true })).toContain("無法判斷先後");
  });

  it("reads the median lead", () => {
    expect(medianSentence(null)).toBeNull();
    expect(medianSentence(0.4)).toBe("第一則報導和公告大約同時");
    expect(medianSentence(12)).toBe("中位數：第一則報導早於公告 12 小時");
    expect(medianSentence(-30)).toBe("中位數：第一則報導晚於公告 30 小時");
  });
});

describe("price lines", () => {
  it("gives the day, the 3 sessions before and the 5 after, coloured red up / green down", () => {
    const lines = priceLines(price());
    expect(lines.map((line) => line.key)).toEqual(["day", "before", "after"]);
    expect(lines[0]).toMatchObject({ label: "12/04 當日", text: "+2.50%（大盤 −0.40%）", tone: "text-up" });
    expect(lines[1].text).toBe("−1.00%，比大盤少 2.00 個百分點");
    expect(lines[1].tone).toBe("text-down");
    expect(lines[2].text).toBe("+1.50%，比大盤多 1.00 個百分點");
  });

  it("says so when the after part has not happened yet or is only partly there", () => {
    const pending = priceLines(
      price({ session_return_pct: null, market_session_pct: null, after: window({ stock_pct: null, market_pct: null, excess_pct: null, sessions: 0 }) }),
    );
    expect(pending[0].text).toBe("這個交易日還沒有價格");
    expect(pending[2].text).toBe("後續的交易日還沒有資料");
    const partial = priceLines(price({ after: window({ sessions: 2 }) }));
    expect(partial[2].text).toContain("（只有 2 個交易日）");
    expect(priceLines(null)).toEqual([]);
  });

  it("reads an unscheduled closure as 休市, not as a missing price", () => {
    const closed = priceLines(price({ closed: true, session_return_pct: null, market_session_pct: null }));
    expect(closed[0].text).toBe("這天休市");
  });
});

describe("notes on a time", () => {
  it("explains a time that is not the plain one", () => {
    expect(basisNote(entry({ time_basis: "first_seen", kind: "media" }))).toContain("首次看到");
    expect(basisNote(entry({ date_only: true, kind: "media" }))).toContain("只標了日期");
    expect(basisNote(entry({ kind: "official", event_kind: "ex_rights", time_basis: "first_seen" }))).toContain("除權息預告");
    expect(basisNote(entry({ kind: "official", event_kind: "material" }))).toBeNull();
    expect(basisNote(entry({ kind: "media", approximate: true }))).toContain("僅供參考");
  });
});

describe("collapsing", () => {
  const groups = Array.from({ length: 25 }, (_, index) => index);

  it("shows only the newest groups first", () => {
    expect(visibleGroups(groups, COLLAPSED_GROUPS)).toHaveLength(COLLAPSED_GROUPS);
    expect(visibleGroups(groups, 100)).toHaveLength(25);
    expect(visibleGroups(groups, -1)).toEqual([]);
  });

  it("shows more from what is loaded, then asks the server for more, then stops", () => {
    expect(moreStep(25, 90, 6)).toEqual({ more: MORE_STEP, needsFetch: false });
    expect(moreStep(25, 90, 20)).toEqual({ more: 5, needsFetch: false });
    expect(moreStep(25, 90, 25)).toEqual({ more: MORE_STEP, needsFetch: true });
    expect(moreStep(25, 28, 25)).toEqual({ more: 3, needsFetch: true });
    expect(moreStep(25, 25, 25)).toBeNull();
  });
});
