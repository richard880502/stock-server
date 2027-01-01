import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { OptionsTilt } from "@/lib/api/types";
import { OptionsTiltBody } from "./options-tilt-card";
import { methodSentence, notReadySentence, stateSentence, trackingSentence } from "./options-tilt-model";

const bullish = (over: Partial<OptionsTilt> = {}): OptionsTilt => ({
  as_of: "2026-12-31",
  window: 250,
  cost_pct: 0.1,
  ready: true,
  sessions: 1700,
  sessions_needed: 0,
  history_start: "2020-01-02",
  latest: { net_value_ntd_k: 1234567, call_net_value_ntd_k: 2000000, put_net_value_ntd_k: 765433, z: 0.5 },
  state: "bullish",
  since: "2026-12-08",
  sessions_in_state: 17,
  switches_past_year: 12,
  index_close: 37289,
  comparison: {
    start: "2020-01-02",
    end: "2026-12-31",
    rule: { annualized_pct: 14.2, max_drawdown_pct: -18.5, in_market_pct: 52.4 },
    buy_and_hold: { annualized_pct: 16.3, max_drawdown_pct: -31.6, in_market_pct: 100 },
  },
  tracking: null,
  series: [
    { date: "2026-12-30", z: -0.4, index_close: 37000 },
    { date: "2026-12-31", z: 0.5, index_close: 37289 },
  ],
  ...over,
});

const bearish = () =>
  bullish({
    state: "bearish",
    latest: { net_value_ntd_k: -250000, call_net_value_ntd_k: 100000, put_net_value_ntd_k: 350000, z: -1.234 },
  });

const tracked = () =>
  bullish({
    tracking: {
      start: "2027-01-04",
      sessions: 20,
      rule_return_pct: 1.25,
      buy_and_hold_return_pct: -3,
      in_market_pct: 50,
    },
  });

const render = (tilt: OptionsTilt) => renderToStaticMarkup(<OptionsTiltBody tilt={tilt} />);

describe("外資選擇權 wording", () => {
  it("says which side and for how long", () => {
    expect(stateSentence(bullish())).toBe("外資的選擇權部位偏多，從 2026-12-08 起已 17 個交易日。");
    expect(stateSentence(bearish())).toBe("外資的選擇權部位偏空，從 2026-12-08 起已 17 個交易日。");
    expect(stateSentence(bullish({ state: null }))).toBeNull();
    expect(methodSentence(bullish())).toContain("最近 250 個交易日的平均比");
  });

  it("not ready: sessions still missing, or waiting for the close", () => {
    expect(notReadySentence(bullish({ sessions_needed: 30 }))).toBe(
      "歷史資料還在回補，還差 30 個交易日才有讀數。",
    );
    expect(notReadySentence(bullish({ sessions_needed: 0 }))).toBe("資料更新中，收盤後再看。");
  });

  it("tracking: before it starts and once it has a record", () => {
    expect(trackingSentence(bullish())).toBe("上線追蹤從 2027-01-04 開始累積，之後才有實際成績。");
    expect(trackingSentence(tracked())).toBe(
      "上線追蹤（2027-01-04 起，20 個交易日）：照指標做 +1.3%，一直抱著 −3.0%。",
    );
  });
});

describe("外資選擇權 card", () => {
  it("bullish: chip, sentence, numbers, line, comparison, cautions", () => {
    const out = render(bullish());
    for (const text of [
      "chip tone-flat", "偏多</span>", "從 2026-12-08 起已 17 個交易日",
      "+12.3 億元", "+0.50 個標準差", "text-up", "12 次", "37,289", "2026-12-31",
      'aria-label="近一年的偏多偏空走勢"', "<polyline",
      "2020-01-02 到 2026-12-31 的歷史回算", "偏多才持股", "+14.2%", "−18.5%", "52%",
      "沒有被證明贏過一直抱著", "只有大約一半的時間持股", "有效的是金額，不是口數",
      "每次換邊扣 0.1% 成本", "這是歷史統計，不是投資建議。",
    ]) {
      expect(out).toContain(text);
    }
  });

  it("bearish: warn tone and negative numbers", () => {
    const out = render(bearish());
    for (const text of ["chip tone-warn", "偏空</span>", "部位偏空", "−2.5 億元", "−1.23 個標準差", "text-down"]) {
      expect(out).toContain(text);
    }
  });

  it("leaves the table out without a comparison, and shows a tracking record", () => {
    const none = render(bullish({ comparison: null }));
    expect(none).not.toContain("<table");
    expect(none).toContain("開始累積");
    const out = render(tracked());
    expect(out).toContain("照指標做 +1.3%");
    expect(out).not.toContain("開始累積");
  });

  it("not ready: only the note and the disclaimer", () => {
    for (const tilt of [bullish({ ready: false, sessions_needed: 30 }), bullish({ state: null, sessions_needed: 30 })]) {
      const out = render(tilt);
      expect(out).toContain("還差 30 個交易日");
      expect(out).toContain("不是投資建議");
      for (const text of ["chip", "<table", "<svg", "上線追蹤", "研究結果"]) expect(out).not.toContain(text);
    }
  });
});
