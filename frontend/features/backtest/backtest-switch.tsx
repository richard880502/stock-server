"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { StrategyLabSection } from "@/features/strategy-lab/strategy-lab-section";
import { type BacktestViewKind, parseView, VIEW_LABEL, viewHref } from "@/features/strategy-lab/lab-logic";
import { BacktestView } from "./backtest-view";

const VIEWS: BacktestViewKind[] = ["single", "lab"];

/** The two-option switch on the 回測 page; the choice lives in `?view=lab` so it can be linked. */
export function BacktestViewSwitch({
  view,
  params,
}: {
  view: BacktestViewKind;
  params: URLSearchParams | null;
}) {
  return (
    <nav className="lab-switch" aria-label="回測類型">
      {VIEWS.map((item) => (
        <Link
          key={item}
          href={viewHref(item, params)}
          scroll={false}
          className="lab-switch-link"
          aria-current={item === view ? "page" : undefined}
        >
          {VIEW_LABEL[item]}
        </Link>
      ))}
    </nav>
  );
}

/** 回測 page: the single-stock backtest (default) or the strategy lab. Needs a <Suspense> parent. */
export function BacktestPageView() {
  const params = useSearchParams();
  const view = parseView(params?.get("view"));
  return (
    <>
      <BacktestViewSwitch view={view} params={params} />
      {view === "lab" ? <StrategyLabSection /> : <BacktestView />}
    </>
  );
}
