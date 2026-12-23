import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { MarketTiming } from "@/lib/api/types";
import { TimingBody } from "./timing-card";
import { conditionSentence, statusSentence, summarySentence } from "./timing-model";

const cash = (over: Partial<MarketTiming> = {}): MarketTiming => ({
  market: "TW",
  window: 60,
  confirm: 3,
  cost_pct: 0.2,
  as_of: "2026-12-22",
  latest_close: 37289,
  history_start: "2019-01-02",
  history_sessions: 1900,
  averages: [
    { window: 60, value: 42811, distance_pct: -12.9 },
    { window: 200, value: null, distance_pct: null },
  ],
  state: "cash",
  last_switch: {
    action: "exit",
    signal_date: "2026-11-02",
    execution_date: "2026-11-03",
    execution_close: 43308,
    change_since_pct: -13.9,
  },
  streak_days: 0,
  days_needed: 3,
  threshold: { value: 42811, distance_pct: -12.9, move_needed_pct: 14.81 },
  high: { close: 49822, date: "2026-10-06", distance_pct: -25.2 },
  low: { close: 26000, date: "2026-01-05" },
  trips: [
    { exit_date: "2026-11-03", exit_close: 43308, entry_date: null, entry_close: null, diff_pct: null, open_diff_pct: -13.9 },
  ],
  summary: { exits: 17, cheaper: 4, average_saved_pct: 8, dearer: 12, average_extra_pct: 4.2, open: true },
  comparison: {
    start_date: "2019-01-02",
    end_date: "2026-12-22",
    rule: { annualized_pct: 15.1, max_drawdown_pct: -20.5, in_market_pct: 70.2 },
    buy_and_hold: { annualized_pct: 18.3, max_drawdown_pct: -31.6, in_market_pct: 100 },
  },
  ...over,
});

const holding = () =>
  cash({
    state: "holding",
    latest_close: 45000,
    last_switch: {
      action: "enter",
      signal_date: "2025-05-20",
      execution_date: "2025-05-21",
      execution_close: 21000,
      change_since_pct: 114.3,
    },
    streak_days: 0,
    threshold: { value: 42811, distance_pct: 5.11, move_needed_pct: -4.86 },
  });

describe("大盤進退場 wording", () => {
  it("out of the market: when it left and what brings it back", () => {
    expect(statusSentence(cash())).toBe("季線規則：空手中。11/03 以 43,308 點出場，之後指數 −13.9%。");
    expect(conditionSentence(cash())).toBe(
      "再進場條件：收盤連續 3 日站上季線（現在 42,811 點，還差 +14.8%）；目前已連續 0 日，還差 3 日。",
    );
  });

  it("holding: the exit condition, and another year is spelled out", () => {
    expect(statusSentence(holding())).toBe("季線規則：持股中。2025/05/21 以 21,000 點進場，之後指數 +114.3%。");
    expect(conditionSentence(holding())).toBe(
      "出場條件：收盤連續 3 日跌破季線（現在 42,811 點，距離 −4.9%）；目前已連續 0 日，還差 3 日。",
    );
  });

  it("already across the line, and a signal not executed yet", () => {
    const above = cash({ streak_days: 1, days_needed: 2, threshold: { value: 42811, distance_pct: 2, move_needed_pct: -1.96 } });
    expect(conditionSentence(above)).toContain("收盤已在季線上方 +2.0%");
    const pending = cash({
      last_switch: { action: "exit", signal_date: "2026-12-22", execution_date: null, execution_close: null, change_since_pct: null },
    });
    expect(statusSentence(pending)).toBe("季線規則：剛轉為空手。12/22 收盤確認出場訊號，下一個交易日收盤賣出。");
  });

  it("sums up the record, the unfinished exit included", () => {
    expect(summarySentence(cash())).toBe(
      "2019 年以來出場 17 次：4 次買回更便宜（平均省 8.0%），12 次買回更貴（平均多付 4.2%），1 次還沒買回。這條規則大多數時候是白忙，它的價值在少數幾次大跌。",
    );
    const good = cash({
      summary: { exits: 2, cheaper: 2, average_saved_pct: 6, dearer: 0, average_extra_pct: null, open: false },
    });
    expect(summarySentence(good)).toBe("2019 年以來出場 2 次：2 次買回更便宜（平均省 6.0%），0 次買回更貴。");
  });
});

describe("大盤進退場 card", () => {
  it("shows both states with the numbers, the comparison and the disclaimer", () => {
    const out = renderToStaticMarkup(<TimingBody timing={cash()} />);
    for (const text of ["空手中", "再進場條件", "尚未買回", "一直抱著", "+18.3%", "−31.6%", "資料不足", "收盤執行。這是歷史統計，不是投資建議。"]) {
      expect(out).toContain(text);
    }
    expect(out).not.toContain("<details open");
    expect(renderToStaticMarkup(<TimingBody timing={holding()} />)).toContain("持股中");
  });

  it("says so when there is not enough history", () => {
    const short = cash({ state: null, threshold: null, summary: null, comparison: null, trips: [] });
    expect(renderToStaticMarkup(<TimingBody timing={short} />)).toContain("資料不足");
    const empty = cash({ latest_close: null, as_of: null, state: null });
    expect(renderToStaticMarkup(<TimingBody timing={empty} />)).toContain("還在回補");
  });
});
