import { describe, expect, it } from "vitest";
import type { StrategyFilter, StrategySpec } from "@/lib/api/strategy-lab-types";
import {
  LEVEL_TEXT,
  STATUS_TEXT,
  describeFilter,
  describeMarketFilter,
  describeRanking,
  describeTiming,
  formatAmount,
  formatShare,
  formatSignedPct,
  isPending,
  levelTone,
} from "./describe";

const filter = (over: Partial<StrategyFilter>): StrategyFilter => ({
  key: "institution_buy",
  label: "法人 60 日買超",
  unit: "分",
  min: null,
  max: null,
  equals: null,
  ...over,
});

const spec = (over: Partial<StrategySpec>): StrategySpec => ({
  name: "法人買超",
  filters: [],
  sort: "institution_buy",
  sort_label: "法人 60 日買超",
  order: "desc",
  top_n: 20,
  hold_sessions: 20,
  rationale: "法人連續買超後，股價容易延續既有趨勢",
  fingerprint: "abc123",
  ...over,
});

describe("formatAmount", () => {
  it("writes percentages without trailing zeros", () => {
    expect(formatAmount(5, "%")).toBe("5%");
    expect(formatAmount(12.5, "%")).toBe("12.5%");
    expect(formatAmount(-3, "%")).toBe("-3%");
    expect(formatAmount(1234.567, "%")).toBe("1,234.57%");
  });

  it("scales money of 1 億元 and above", () => {
    expect(formatAmount(2e8, "元")).toBe("2 億元");
    expect(formatAmount(1.5e8, "元")).toBe("1.5 億元");
    expect(formatAmount(-2e8, "元")).toBe("-2 億元");
  });

  it("scales money of 1 萬元 and above with thousands separators", () => {
    expect(formatAmount(2e7, "元")).toBe("2,000 萬元");
    expect(formatAmount(12345678.9, "元")).toBe("1,234.57 萬元");
  });

  it("keeps small money amounts as they are", () => {
    expect(formatAmount(500, "元")).toBe("500 元");
    expect(formatAmount(2.5, "元")).toBe("2.5 元");
    expect(formatAmount(-3, "元")).toBe("-3 元");
  });

  it("puts other units after a space and drops an empty unit", () => {
    expect(formatAmount(60, "分")).toBe("60 分");
    expect(formatAmount(3, "倍")).toBe("3 倍");
    expect(formatAmount(1234.5, "分")).toBe("1,234.5 分");
    expect(formatAmount(12, "")).toBe("12");
  });
});

describe("describeFilter", () => {
  it("reads a boolean condition as 是", () => {
    expect(describeFilter(filter({ equals: true }))).toBe("法人 60 日買超：是");
  });

  it("reads a boolean condition that must be off as 否", () => {
    expect(describeFilter(filter({ equals: false }))).toBe("法人 60 日買超：否");
  });

  it("reads a range as 介於 … 到", () => {
    expect(describeFilter(filter({ min: 10, max: 60 }))).toBe("法人 60 日買超 介於 10 分 到 60 分");
  });

  it("reads a lower bound as 至少", () => {
    expect(describeFilter(filter({ min: 10 }))).toBe("法人 60 日買超 至少 10 分");
  });

  it("reads an upper bound as 不超過", () => {
    expect(describeFilter(filter({ max: 60 }))).toBe("法人 60 日買超 不超過 60 分");
  });

  it("says so when nothing is set", () => {
    expect(describeFilter(filter({}))).toBe("法人 60 日買超（沒有設定範圍）");
  });
});

describe("describeRanking", () => {
  it("reads a descending ranking", () => {
    expect(describeRanking(spec({}))).toBe("依「法人 60 日買超」由高到低排序，取前 20 檔，每 4 週換股一次");
  });

  it("reads an ascending ranking", () => {
    expect(describeRanking(spec({ order: "asc", top_n: 10, hold_sessions: 5 }))).toBe(
      "依「法人 60 日買超」由低到高排序，取前 10 檔，每 1 週換股一次",
    );
  });
});

describe("status and verdict wording", () => {
  it("names every run status", () => {
    expect(STATUS_TEXT).toEqual({
      rejected: "提案不合規定，沒有執行",
      queued: "排隊中",
      running: "回測中",
      done: "已完成",
      failed: "回測失敗",
    });
  });

  it("names every verdict level", () => {
    expect(LEVEL_TEXT).toEqual({
      pass: "通過",
      weak: "有疑慮",
      fail: "未通過",
      insufficient: "樣本不足",
    });
  });

  it("maps a verdict level to a tone", () => {
    expect([levelTone("pass"), levelTone("weak"), levelTone("fail"), levelTone("insufficient")]).toEqual([
      "good",
      "warn",
      "bad",
      "muted",
    ]);
  });

  it("polls only queued and running runs", () => {
    expect([isPending("queued"), isPending("running"), isPending("done"), isPending("failed"), isPending("rejected")])
      .toEqual([true, true, false, false, false]);
  });
});

describe("numbers with a sign", () => {
  it("always signs a percentage and keeps 2 decimals", () => {
    expect(formatSignedPct(12.34)).toBe("+12.34%");
    expect(formatSignedPct(-5)).toBe("-5.00%");
    expect(formatSignedPct(0)).toBe("+0.00%");
    expect(formatSignedPct(null)).toBe("—");
    expect(formatSignedPct(undefined)).toBe("—");
    expect(formatSignedPct(Number.NaN)).toBe("—");
  });

  it("rounds a share to whole percent", () => {
    expect(formatShare(0.6875)).toBe("69%");
    expect(formatShare(0)).toBe("0%");
    expect(formatShare(null)).toBe("—");
    expect(formatShare(Number.NaN)).toBe("—");
  });
});

describe("market timing wording", () => {
  const rule = { kind: "index_above_ma" as const, window: 60, confirm: 3 };

  it("states both directions of the rule", () => {
    expect(describeMarketFilter(rule)).toBe(
      "大盤擇時：加權指數連 3 日跌破 60 日均線出場、連 3 日站上進場；出場期間持有現金",
    );
  });

  it("marks a result of the old rule", () => {
    const stored = { latest_invested: true, exits: 2, reentries: 1, cash_share: 0.5 };
    expect(describeMarketFilter(rule, true)).toContain("舊版規則");
    expect(describeTiming(stored)).toContain("舊版擇時規則");
    expect(describeTiming({ ...stored, rule_version: 2 })).not.toContain("舊版");
  });
});
