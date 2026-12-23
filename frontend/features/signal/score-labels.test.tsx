import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SignalSection } from "@/features/terminal/ai-parts";
import type { Regime, Signal } from "@/lib/api/types";
import { FactorsCard } from "./evidence-cards";
import { VerdictHero } from "./verdict-hero";

const signal = (regime: Regime) =>
  ({
    symbol: "2330.TW",
    as_of: "2026-11-27",
    strategy_version: "regime_v1",
    score: 38,
    action: "reduce",
    regime,
    confidence: 0.6,
    factors: { trend: 30, momentum: 40, volume: 50, relative_strength: 35, risk_quality: 45 },
    alerts: [],
    observations: 500,
  }) as unknown as Signal;

const views = (regime: Regime) => [
  renderToStaticMarkup(<VerdictHero signal={signal(regime)} name="台積電" alertCount={0} />),
  renderToStaticMarkup(
    <SignalSection signal={signal(regime)} loading={false} syncing={false} marketEnvironment={null} chipFlow={null} />,
  ),
];

describe("a stock's own score", () => {
  it.each(["risk_on", "neutral", "risk_off"] as const)("shows no market regime label for %s", (regime) => {
    for (const out of [...views(regime), renderToStaticMarkup(<FactorsCard signal={signal(regime)} />)]) {
      expect(out).not.toMatch(/Risk-on|Risk-off|Neutral|風險偏好|風險趨避|regime_v1/);
    }
  });

  it("names the score and says it is not an entry or exit verdict", () => {
    for (const out of views("risk_off")) {
      expect(out).toContain("技術訊號分數（參考）");
      expect(out).toContain("訊號分數");
      expect(out).toContain("不是進出場結論");
      expect(out).not.toContain("綜合分數");
    }
  });
});
