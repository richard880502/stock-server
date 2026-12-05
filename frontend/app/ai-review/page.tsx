import { Suspense } from "react";
import { AiReviewPage } from "@/features/ai-review/ai-review-page";

export const metadata = { title: "AI 成績單 — Quant Signal" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <AiReviewPage />
    </Suspense>
  );
}
