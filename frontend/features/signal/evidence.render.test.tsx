import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Alert, ChipFlow } from "@/lib/api/types";
import { alertSentence } from "./alert-text";
import { ChipPanel } from "./chip-panel";
import { AlertsCard, type SourcedAlert } from "./evidence-cards";

/** One sample per alert code the backend emits, with the fields each engine attaches. */
const SAMPLES: Record<string, Alert["evidence"]> = {
  abnormal_volume: { z_score: 2.8, volume: 12_345_000 },
  opening_gap: { gap_pct: -3.2, average_range_pct: 1.5 },
  price_volume_divergence: { volume_ratio: 0.6 },
  narrow_leadership: { above_ma20_pct: 40, index_close: 23000 },
  breadth_breakdown: { above_ma20_change_pp: -18 },
  breadth_thrust: { three_day_advance_ratio_pct: 68, above_ma20_pct: 60 },
  institutional_outflow: { net_flow_z_score: -2.3, net_flow: -35_000_000_000 },
  leverage_overheat: { margin_change_z_score: 2.1, above_ma20_pct: 45 },
  price_flow_divergence: { price_return_5d: 0.045, foreign_net_5d: -1_234_000 },
  branch_buy_concentration: { ratio: 0.4 },
  branch_day_trade_activity: { ratio: 0.3 },
};

const alert = (code: string, evidence: Alert["evidence"]): SourcedAlert => ({
  code,
  evidence,
  severity: "medium",
  title: "提示",
  source: "symbol",
});

/** What is on screen before anything is opened, as text. */
const visible = (markup: string) =>
  markup.replace(/<details[\s\S]*?<\/details>/g, "").replace(/<[^>]*>/g, " ");

describe("alert wording", () => {
  it("has a Chinese sentence for every code with a numeric evidence", () => {
    for (const [code, evidence] of Object.entries(SAMPLES)) {
      expect(alertSentence({ code, evidence }), code).toBeTruthy();
    }
    expect(alertSentence({ code: "abnormal_volume", evidence: SAMPLES.abnormal_volume })).toBe(
      "最近一個交易日成交 12,345 張，比近 60 日平均高 2.8 倍標準差。",
    );
  });

  it("says nothing rather than half a sentence", () => {
    expect(alertSentence({ code: "abnormal_volume", evidence: { z_score: 3 } })).toBeNull();
    expect(alertSentence({ code: "new_code", evidence: { x: 1 } })).toBeNull();
    expect(alertSentence({ code: "foreign_flow_streak", evidence: { streak: 4 } })).toBeNull();
  });

  it("keeps field names off the screen, with the values under 細節", () => {
    for (const [code, evidence] of Object.entries(SAMPLES)) {
      const markup = renderToStaticMarkup(<AlertsCard alerts={[alert(code, evidence)]} />);
      expect(visible(markup), code).not.toMatch(/[a-z]+_[a-z0-9_]+|\b(volume|ratio|streak)\b/);
      expect(markup, code).toContain("細節");
      // every known field has a label, so not even the details show a raw name
      for (const key of Object.keys(evidence)) expect(markup.replace(/<[^>]*>/g, " "), code).not.toContain(key);
    }
  });
});

const CHIP = {
  as_of: "2026-12-23",
  score: 60,
  institutional_observations: 120,
  branch_observations: 0,
  branch_data_available: false,
  metrics: {
    foreign_net_5d: 1000,
    investment_trust_net_5d: 0,
    dealer_net_5d: 0,
    foreign_streak: 1,
    investment_trust_streak: 0,
    foreign_holding_ratio: 70,
    foreign_holding_change_5d: 0.5,
  },
} as unknown as ChipFlow;

describe("ChipPanel branch section", () => {
  it("is absent, licence wording included, without branch data", () => {
    for (const chipFlow of [CHIP, null]) {
      const markup = renderToStaticMarkup(<ChipPanel chipFlow={chipFlow} />);
      expect(markup).not.toContain("授權");
      // "百分點" is a unit, not a mention of broker branches
      expect(markup.replaceAll("百分點", "")).not.toContain("分點");
    }
  });

  it("appears when branch data is loaded", () => {
    const markup = renderToStaticMarkup(
      <ChipPanel chipFlow={{ ...CHIP, branch_data_available: true, branch_observations: 9 }} />,
    );
    expect(markup).toContain("分點資料");
    expect(markup).toContain("共 9 筆");
  });
});
