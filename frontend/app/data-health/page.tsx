import { Suspense } from "react";
import { DataHealthPage } from "@/features/data-health/data-health-page";

export const metadata = { title: "資料健康狀態 — Quant Signal" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <DataHealthPage />
    </Suspense>
  );
}
