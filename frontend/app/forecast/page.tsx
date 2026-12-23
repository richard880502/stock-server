import { Suspense } from "react";
import { ForecastView } from "@/features/forecast/forecast-view";

export const metadata = { title: "波動範圍 — Quant Signal" };

export default function ForecastPage() {
  return (
    <Suspense fallback={null}>
      <ForecastView />
    </Suspense>
  );
}
