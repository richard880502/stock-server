import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ClosedTrade, PerformanceReport, TradeStats } from "@/lib/api/paper-performance";
import { PerformanceView } from "./performance-card";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);

const NO_TRADES: TradeStats = {
  count: 0, wins: 0, losses: 0, flats: 0, win_rate: null, avg_win: null, avg_loss: null,
  avg_win_pct: null, avg_loss_pct: null, payoff_ratio: null, profit_factor: null,
  expectancy: null, expectancy_pct: null, avg_holding_days: null, total_pnl: 0, best: null, worst: null,
};

const TRADE: ClosedTrade = {
  symbol: "2330.TW", opened_on: "2026-11-02", closed_on: "2026-11-09", holding_days: 7, cost: 100142,
  trading_pnl: 9371, dividends: 0, pnl: 9371, pnl_pct: 9.36, origin: "manual",
};

const EMPTY: PerformanceReport = {
  account_id: "acc", window: "all", since: null, as_of: "2026-12-04",
  sample: { closed_trades: 0, equity_days: 0, min_trades: 5, min_days: 20, enough_trades: false, enough_days: false, open_positions: 0 },
  returns: { start: null, end: null, base_date: null, account_return_pct: null, compared_from: null, compared_through: null, compared_account_return_pct: null, benchmark_return_pct: null, excess_pct: null, benchmark_note: null, account_drawdown: null, benchmark_drawdown: null },
  points: [], trades: NO_TRADES, by_origin: { ai: NO_TRADES, manual: NO_TRADES, mixed: NO_TRADES },
  histogram: [], recent_trades: [],
  insights: [{ code: "thin_trades", text: "還沒有已平倉的交易，勝率與損益分布要等賣出之後才會出現。" }],
  notes: [],
};

const STATS: TradeStats = {
  ...NO_TRADES, count: 5, wins: 2, losses: 2, flats: 1, win_rate: 0.4, avg_win: 750, avg_loss: -1150,
  avg_win_pct: 0.75, avg_loss_pct: -1.15, payoff_ratio: 0.65, profit_factor: 0.6522, expectancy: -160,
  expectancy_pct: -0.16, avg_holding_days: 2.8, total_pnl: -800, best: TRADE, worst: { ...TRADE, pnl: -2000, pnl_pct: -2 },
};

const FULL: PerformanceReport = {
  ...EMPTY,
  sample: { closed_trades: 5, equity_days: 3, min_trades: 5, min_days: 20, enough_trades: true, enough_days: false, open_positions: 1 },
  returns: {
    start: "2026-11-02", end: "2026-11-04", base_date: "2026-10-30", account_return_pct: 2,
    compared_from: "2026-10-30", compared_through: "2026-11-03", compared_account_return_pct: 3, benchmark_return_pct: 1, excess_pct: 2,
    benchmark_note: "加權指數的收盤資料只到 2026-11-03，與大盤的比較只算到這一天。",
    account_drawdown: { depth_pct: -3, peak_date: "2026-11-03", trough_date: "2026-11-04", recovered: false, recovered_date: null, current_pct: -3 },
    benchmark_drawdown: null,
  },
  points: [
    { date: "2026-10-30", equity: 990000, account_index: 100, benchmark_index: 100, net_transfer: 0, drawdown_pct: 0, base: true },
    { date: "2026-11-02", equity: 1000000, account_index: 100, benchmark_index: 100, net_transfer: 0, drawdown_pct: 0 },
    { date: "2026-11-03", equity: 1030000, account_index: 103, benchmark_index: 101, net_transfer: 0, drawdown_pct: 0 },
    { date: "2026-11-04", equity: 1020000, account_index: 102, benchmark_index: null, net_transfer: 0, drawdown_pct: -0.97 },
  ],
  trades: STATS,
  by_origin: { ai: NO_TRADES, manual: STATS, mixed: NO_TRADES },
  histogram: [{ lo: null, hi: -1, count: 2 }, { lo: -1, hi: 0, count: 0 }, { lo: 0, hi: 0, count: 1 }, { lo: 0, hi: 1, count: 3 }],
  recent_trades: [TRADE],
  insights: [{ code: "negative_expectancy", text: "每筆交易平均虧損 NT$160（已含手續費與交易稅）。" }],
  notes: ["交易統計取這段期間內賣出了結的交易，和報酬不是同一個起算點。"],
};

describe("performance report view", () => {
  it("says plainly that an empty account has nothing to conclude", () => {
    const markup = html(<PerformanceView report={EMPTY} />);
    expect(markup).toContain("樣本還很小");
    expect(markup).toContain("還沒有已平倉的交易");
    expect(markup).toContain("這個區間還沒有賣出的交易");
    expect(markup).toContain("至少要有兩個交易日");
    expect(markup).not.toContain("單筆損益分布（％）");
  });

  it("shows the statistics, distribution, origin split and the chart", () => {
    const markup = html(<PerformanceView report={FULL} />);
    expect(markup).toContain("勝率");
    expect(markup).toContain("40%");
    expect(markup).toContain("0.65");
    expect(markup).toContain("單筆損益分布（％）");
    expect(markup).toContain("&lt;−1%");
    expect(markup).toContain("0~1%");
    expect(markup).toContain("AI 提案");
    expect(markup).toContain("還沒有完全由 AI 提案完成的交易");
    expect(markup).toContain("尚未回到高點");
    expect(markup).toContain("2330.TW");
    expect(markup).toContain("每筆交易平均虧損");
    expect(markup).toContain("加權指數的收盤資料只到 2026-11-03");
    expect(markup).toContain("不是同一個起算點");
    expect(markup).toContain("同期帳戶報酬");
    expect(markup).toContain("帳戶與加權指數的報酬指數");
    // 3 of 20 equity days: still flagged as a thin sample, trades are enough
    expect(markup).toContain("樣本還很小");
  });

  it("puts losses on the green side and gains on the red side of the histogram", () => {
    const markup = html(<PerformanceView report={FULL} />);
    expect(markup).toContain('data-side="down"');
    expect(markup).toContain('data-side="up"');
    expect(markup).toContain('data-side="flat"');
    expect(markup).toContain("持平");
  });

  it("does not call the smallest win a loss when every trade is a win", () => {
    const wins: TradeStats = { ...STATS, wins: 5, losses: 0, flats: 0, avg_loss: null, avg_loss_pct: null, profit_factor: null, win_rate: 1, worst: { ...TRADE, pnl: 100, pnl_pct: 0.1 } };
    const markup = html(<PerformanceView report={{ ...FULL, trades: wins }} />);
    expect(markup).toContain("賺最少的一筆");
    expect(markup).not.toContain("最賠的一筆");
    expect(markup).toContain("沒有虧損");
  });
});
