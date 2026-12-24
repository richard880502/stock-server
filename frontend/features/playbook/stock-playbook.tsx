"use client";

import { stockHref } from "@/lib/stock-routes";
import { DebatePanel } from "./debate-panel";
import type { DebateControl } from "./use-debate";
import { usePlaybookStock } from "./use-playbook";
import { PlaybookStockCard } from "./verdict-card";

/** The rule card with the debate about it right below, both reading the same verdict. */
export function StockPlaybook({
  symbol,
  debate,
  pastDate = false,
}: {
  symbol: string;
  debate: DebateControl;
  pastDate?: boolean;
}) {
  const stock = usePlaybookStock(symbol);
  return (
    <>
      <PlaybookStockCard stock={stock} pastDate={pastDate} />
      {debate.open && (
        <section className="card pb-card" aria-label="多空辯論">
          <h3 className="card-title">多空辯論</h3>
          <DebatePanel key={symbol} debate={debate} rule={stock.data} />
        </section>
      )}
    </>
  );
}

/** The debate where the rule card is not on the page (the 看盤 rail): it names the conclusion itself. */
export function DebateWithRule({ symbol, debate }: { symbol: string; debate: DebateControl }) {
  const { data } = usePlaybookStock(symbol);
  return <DebatePanel key={symbol} debate={debate} rule={data} cardHref={stockHref(symbol)} />;
}
