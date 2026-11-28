import { describe, expect, it } from "vitest";
import {
  attentionLine,
  categoryChips,
  divergenceLine,
  headlineLabel,
  heatTitle,
  historyBars,
  historySummary,
  levelFromZ,
  levelLabel,
  moodShares,
  relativeTime,
  safeUrl,
  sentimentHref,
  sourceHost,
  taipeiDate,
  toneShares,
  visibleLabel,
  windowLabel,
} from "./sentiment-model";

describe("level labels", () => {
  it("maps every level, unknown for anything else", () => {
    expect(levelLabel("high")).toBe("明顯升溫");
    expect(levelLabel("normal")).toBe("與平常相當");
    expect(levelLabel("low")).toBe("偏少");
    expect(levelLabel("unknown")).toBe("資料不足");
    expect(levelLabel(null)).toBe("資料不足");
    expect(levelLabel("weird")).toBe("資料不足");
  });
  it("list rows derive a level from z", () => {
    expect(levelFromZ(2.4)).toBe("high");
    expect(levelFromZ(0.3)).toBe("normal");
    expect(levelFromZ(-1.5)).toBe("low");
    expect(levelFromZ(null)).toBe("unknown");
    expect(levelFromZ(Number.NaN)).toBe("unknown");
  });
});

describe("attentionLine", () => {
  it("N times from today's count over the baseline mean", () => {
    expect(attentionLine(12, { baseline_mean: 4, z: 2.4 })).toBe("為平常的 3 倍");
    expect(attentionLine(5, { baseline_mean: 4.1 })).toBe("為平常的 1.2 倍");
  });
  it("falls back to z for a zero / null baseline, never ∞ or NaN", () => {
    expect(attentionLine(3, { baseline_mean: 0, z: 2.4 })).toBe("z 值 2.4");
    expect(attentionLine(3, { baseline_mean: null, z: 1 })).toBe("z 值 1");
    expect(attentionLine(null, { baseline_mean: 4, z: 1.5 })).toBe("z 值 1.5");
    expect(attentionLine(3, { baseline_mean: 0, z: null })).toBeNull();
    expect(attentionLine(undefined, undefined)).toBeNull();
    const line = attentionLine(3, { baseline_mean: 0, z: Number.POSITIVE_INFINITY });
    expect(line === null || !/∞|NaN|Infinity/.test(line)).toBe(true);
  });
});

describe("share bars and the under-5 rule", () => {
  it("shows ratios with five or more classified items", () => {
    const tone = toneShares({ bullish: 20, neutral: 14, bearish: 6 });
    expect(tone.enough).toBe(true);
    expect(tone.parts.map((p) => p.pct)).toEqual([0.5, 0.35, 0.15]);
    expect(tone.note).toBeNull();
  });
  it("hides ratios and says why with fewer than five", () => {
    const tone = toneShares({ bullish: 2, neutral: 1, bearish: 1 });
    expect(tone.enough).toBe(false);
    expect(tone.parts.every((p) => p.pct === null)).toBe(true);
    expect(tone.parts.map((p) => p.count)).toEqual([2, 1, 1]);
    expect(tone.note).toBe("樣本不足 5 則，不顯示比例");
  });
  it("handles missing and null counts", () => {
    expect(toneShares(null).total).toBe(0);
    expect(toneShares({ bullish: null }).enough).toBe(false);
    expect(moodShares({ pushes: 180, boos: 20 }).parts.map((p) => p.pct)).toEqual([0.9, 0.1]);
    expect(moodShares({ pushes: 3, boos: 1 }).enough).toBe(false);
  });
  it("labels only with enough sample", () => {
    expect(visibleLabel("偏多", 34)).toBe("偏多");
    expect(visibleLabel("偏多", 4)).toBeNull();
    expect(visibleLabel("偏多", null)).toBeNull();
    expect(visibleLabel(null, 40)).toBeNull();
  });
});

describe("history bars", () => {
  it("scales to the maximum and keeps gaps as gaps", () => {
    const bars = historyBars([{ date: "2026-11-26", n: 2 }, { date: "2026-11-27", n: null }, { date: "2026-11-28", n: 4 }], (r) => r.n);
    expect(bars.map((b) => b.height)).toEqual([0.5, 0, 1]);
    expect(bars[1].value).toBeNull();
    expect(historySummary(bars, "則")).toContain("合計 6 則");
  });
  it("all zero or empty", () => {
    expect(historyBars([{ date: "d", n: 0 }], (r) => r.n)[0].height).toBe(0);
    expect(historyBars(null, () => 1)).toEqual([]);
    expect(historySummary([], "則")).toBe("近期每日資料不足");
  });
});

describe("divergenceLine", () => {
  const a = (level: string, sudden = false) => ({ level, sudden });
  it.each([
    ["high", "normal", false, "媒體報導升溫，股板討論沒有跟上。"],
    ["high", "low", false, "媒體報導升溫，股板討論沒有跟上。"],
    ["normal", "high", false, "股板討論升溫，但沒有相應的新聞。"],
    ["low", "normal", true, "股板討論升溫，但沒有相應的新聞。"],
    ["high", "high", false, "媒體與股板同時升溫。"],
    ["high", "normal", true, "媒體與股板同時升溫。"],
    ["normal", "normal", false, null],
    ["low", "low", false, null],
    ["unknown", "high", false, null],
    ["high", "unknown", false, null],
  ])("media %s crowd %s sudden %s", (m, c, sudden, expected) => {
    expect(divergenceLine(a(m), a(c, sudden))).toBe(expected);
  });
  it("null payloads give nothing", () => {
    expect(divergenceLine(null, undefined)).toBeNull();
  });
});

describe("time, links, labels", () => {
  const now = new Date("2026-11-29T12:00:00Z");
  it("relative time", () => {
    expect(relativeTime("2026-11-29T11:59:50Z", now)).toBe("剛剛");
    expect(relativeTime("2026-11-29T11:30:00Z", now)).toBe("30 分鐘前");
    expect(relativeTime("2026-11-29T06:00:00Z", now)).toBe("6 小時前");
    expect(relativeTime("2026-11-27T12:00:00Z", now)).toBe("2 天前");
    expect(relativeTime(null, now)).toBe("—");
    expect(relativeTime("garbage", now)).toBe("—");
    expect(relativeTime("2026-11-29T06:00:00Z", null)).toBe("—");
  });
  it("only http(s) urls are links", () => {
    expect(safeUrl("https://example.com/a")).toBe("https://example.com/a");
    expect(safeUrl("javascript:alert(1)")).toBeNull();
    expect(safeUrl("data:text/html,x")).toBeNull();
    expect(safeUrl("not a url")).toBeNull();
    expect(safeUrl(null)).toBeNull();
  });
  it("source host", () => {
    expect(sourceHost("rss:example.com", null)).toBe("example.com");
    expect(sourceHost(null, "https://news.example.org/x")).toBe("news.example.org");
    expect(sourceHost(null, null)).toBe("—");
  });
  it("headline labels and categories", () => {
    expect(headlineLabel("bullish")).toBe("偏多");
    expect(headlineLabel(null)).toBe("未分類");
    expect(headlineLabel("other")).toBe("未分類");
    expect(categoryChips({ 其他: 1, 標的: 3, 請益: null, 新聞: 2 })).toEqual([
      { name: "標的", count: 3 },
      { name: "新聞", count: 2 },
      { name: "其他", count: 1 },
    ]);
    expect(categoryChips(null)).toEqual([]);
  });
  it("links to the sentiment anchor", () => {
    expect(sentimentHref("2330.TW")).toBe("/stock/2330.TW#sentiment");
  });
});

describe("the current window's label", () => {
  // 2026-11-28T17:00Z is Sunday 29 Nov 01:00 in Taipei (still Saturday in UTC)
  const sundayOneAm = new Date("2026-11-28T17:00:00Z");
  it("dates are Taipei calendar dates whatever the viewer's zone", () => {
    expect(taipeiDate(sundayOneAm)).toBe("2026-11-29");
    expect(taipeiDate(new Date("2026-11-29T15:59:59Z"))).toBe("2026-11-29");
    expect(taipeiDate(new Date("2026-11-29T16:00:00Z"))).toBe("2026-11-30");
  });
  it("近 24 小時 only for today's as_of with a server that sends window_hours", () => {
    const block = { window_hours: 24, window_start: "2026-11-27T17:00:00Z" };
    expect(windowLabel(block, "2026-11-29", sundayOneAm)).toBe("近 24 小時");
    expect(windowLabel(block, "2026-11-28", sundayOneAm)).toBe("當日");
    expect(windowLabel({}, "2026-11-29", sundayOneAm)).toBe("當日"); // an older API
    expect(windowLabel(null, "2026-11-29", sundayOneAm)).toBe("當日");
    expect(windowLabel(block, null, sundayOneAm)).toBe("當日");
    expect(windowLabel(block, "2026-11-29", null)).toBe("當日");
  });
  it("home list titles carry the window once loaded", () => {
    expect(heatTitle("媒體報導最多", { window_hours: 24, as_of: "2026-11-29" }, sundayOneAm)).toBe("媒體報導最多（近 24 小時）");
    expect(heatTitle("股板討論最多", { as_of: "2026-11-29" }, sundayOneAm)).toBe("股板討論最多（當日）");
    expect(heatTitle("媒體報導最多", null, sundayOneAm)).toBe("媒體報導最多");
  });
  it("a zero count is said in words with the window's own name", () => {
    expect(attentionLine(0, { baseline_mean: 3.1 }, "近 24 小時")).toBe("近 24 小時尚無；平常每日約 3.1");
    expect(attentionLine(0, { baseline_mean: null })).toBe("當日尚無");
    expect(attentionLine(0, { baseline_mean: 3 }, "當日")).not.toMatch(/今日|0 倍/);
  });
});
