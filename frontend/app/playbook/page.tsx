import { Suspense } from "react";
import { PlaybookPage } from "@/features/playbook-page/playbook-page";

export const metadata = { title: "進出場 — Quant Signal" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <PlaybookPage />
    </Suspense>
  );
}
