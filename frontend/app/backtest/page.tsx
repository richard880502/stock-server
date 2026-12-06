import { Suspense } from "react";
import { BacktestPageView } from "@/features/backtest/backtest-switch";

export const metadata = { title: "策略回測 — Quant Signal" };

export default function BacktestPage() {
  return (
    <Suspense fallback={null}>
      <BacktestPageView />
    </Suspense>
  );
}
