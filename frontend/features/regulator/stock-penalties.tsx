"use client";

import { Card } from "@/components/card";
import type { Layer } from "@/features/sentiment/use-sentiment";
import type { RegulatorNoticePage } from "@/lib/api/regulator";
import { NoticeList } from "./regulator-card";
import { coverageNote } from "./regulator-model";
import { useStockPenalties } from "./use-regulator";

/**
 * Penalties whose title names this company, newest first, each linking to the FSC's own page.
 * Nothing at all is drawn while loading, on a failure, when the API has no such route or when
 * there is no penalty: most stocks have none, and an empty box would only add noise.
 */
export function StockPenaltiesView({ layer }: { layer: Layer<RegulatorNoticePage> }) {
  const view = layer.view;
  if (view.phase !== "ready" || view.data.items.length === 0) return null;
  const note = coverageNote(view.data.coverage_from);
  return (
    <div id="regulator" className="stock-sec stock-main">
      <Card title="標題提及本公司的主管機關裁罰" sub="依標題用公司名稱比對，不保證受處分的就是這家公司，請以金管會原文為準；僅供參考，不是買賣訊號。" className="reg-card">
        <NoticeList items={view.data.items} />
        {view.data.total > view.data.items.length && (
          <p className="today-meta">另有 {view.data.total - view.data.items.length} 則較早的紀錄，請至金管會網站查詢。</p>
        )}
        {note && <p className="today-meta">{note}</p>}
      </Card>
    </div>
  );
}

/** `asOf` is the page's raw query value: only a full `YYYY-MM-DD` is sent, anything else means today. */
export function StockPenalties({ symbol, asOf }: { symbol: string; asOf?: string | null }) {
  const day = /^\d{4}-\d{2}-\d{2}$/.test(asOf ?? "") ? (asOf as string) : null;
  return <StockPenaltiesView layer={useStockPenalties(symbol, day)} />;
}
