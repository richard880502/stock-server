"use client";

import { AsOfControl } from "@/components/as-of-control";
import { TargetLine } from "@/components/target-line";
import { useDashboard } from "@/lib/dashboard-context";
import { useSymbolParam } from "@/lib/use-symbol-param";
import { ForecastPanel } from "./forecast-panel";

export function ForecastView() {
  const { query } = useDashboard();
  useSymbolParam();
  return (
    <>
      <div className="view-heading">
        <h1>波動範圍</h1>
        <p>只表示過去的波動大小，不能判斷漲跌。</p>
        <TargetLine>
          <AsOfControl />
        </TargetLine>
      </div>
      {/* Remount (and clear the report) whenever the shared symbol or date changes. */}
      <ForecastPanel
        key={`${query.symbol}|${query.asOf}`}
        symbol={query.symbol}
        asOf={query.asOf}
      />
    </>
  );
}
