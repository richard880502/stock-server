import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SignalSection } from "@/features/terminal/ai-parts";
import { QuoteHeader } from "@/features/terminal/quote-header";
import type { LiveState } from "@/features/terminal/types";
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

  it("leads with the number; the band is a description, not an instruction", () => {
    for (const out of views("risk_off")) {
      expect(out).toContain("分數區間：降低風險（35 分以上、未滿 50 分）");
      expect(out).toContain("不看大盤進退場，也不是買賣建議");
      expect(out).not.toMatch(/控制曝險|<strong[^>]*>降低風險|tone-(up|down)/);
    }
    const [hero] = views("risk_off");
    expect(hero.match(/<h2[\s\S]*?<\/h2>/)?.[0].replace(/<[^>]*>/g, "")).toBe("2330.TW：訊號分數 38 / 100");
  });

  it("shows a neutral, named score in the quote header badge", () => {
    const out = renderToStaticMarkup(
      <QuoteHeader symbol="2330.TW" name="台積電" signal={signal("neutral")} live={{ enabled: false, status: "idle", quotes: new Map() } as unknown as LiveState} />,
    );
    expect(out).toContain(">訊號 38</span>");
    expect(out).toContain('title="訊號分數 38（2026-11-27）。僅供參考，不是進出場結論。"');
    expect(out).not.toMatch(/降低風險|確定性訊號/);
  });
});
