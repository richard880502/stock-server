import type { TodayMarket } from "@/lib/api/playbook";

/** Block 1: where the market rule stands and what would change it. All three sentences are the backend's. */
export function MarketLine({ market }: { market: TodayMarket }) {
  return (
    <section className="ta-block" aria-label="大盤">
      <p className="ta-state">{market.state_text}</p>
      <p>{market.change_text}</p>
      <p className="note">{market.summary_text}</p>
    </section>
  );
}
