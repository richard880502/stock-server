import { rebalanceEvery } from "@/features/strategy-lab/describe";
import type { StudyCurve } from "@/lib/api/types";
import { curveGeometry, formatStudyPct } from "./study-model";

/** The preset's equity curve against the whole-market average, as a small line chart. */
export function PresetCurve({ curve, label }: { curve: StudyCurve; label: string }) {
  const g = curveGeometry(curve.points);
  if (!g) return null;
  const first = curve.points[0];
  const last = curve.points[curve.points.length - 1];
  /** Excess return when the first purchase is delayed by one, two, … sample dates. */
  const starts = (curve.start_excess_pct ?? []).filter((value) => typeof value === "number");
  const startLow = formatStudyPct(Math.min(...starts));
  const startHigh = formatStudyPct(Math.max(...starts));
  const startLine =
    starts.length === 0
      ? null
      : starts.length === 1
        ? `晚 1 週開始買，比平均多 ${startLow}`
        : `晚 1 至 ${starts.length} 週開始買，比平均多 ${startLow} 至 ${startHigh}`;

  return (
    <figure className="sc-curve">
      <svg
        viewBox={`0 0 ${g.width} ${g.height}`}
        className="sc-curve-svg"
        role="img"
        aria-label={`${label}：${rebalanceEvery(curve.hold_sessions)}，期間報酬 ${formatStudyPct(
          curve.total_return_pct,
        )}，同期全體流動股平均 ${formatStudyPct(curve.benchmark_return_pct)}`}
      >
        <line className="sc-curve-base" x1={0} x2={g.width} y1={g.baseline} y2={g.baseline} />
        <path className="sc-curve-line sc-curve-bench" d={g.benchmark} fill="none" />
        <path className="sc-curve-line sc-curve-equity" d={g.equity} fill="none" />
      </svg>
      <figcaption className="sc-curve-cap">
        <span className="num">
          <span className="sc-curve-key sc-curve-key-equity" />這份名單 {formatStudyPct(curve.total_return_pct)}
        </span>
        <span className="num">
          <span className="sc-curve-key sc-curve-key-bench" />全體流動股平均{" "}
          {formatStudyPct(curve.benchmark_return_pct)}
        </span>
        <span className="num">
          最大回落 {formatStudyPct(curve.max_drawdown_pct)}（平均{" "}
          {formatStudyPct(curve.benchmark_max_drawdown_pct)}）
        </span>
        <span className="num">
          換股 {curve.rebalances} 次，已扣交易成本共 {formatStudyPct(-curve.cost_paid_pct)}
        </span>
        {startLine && <span className="num">{startLine}</span>}
        <span className="num">
          {first.day} 至 {last.day}
        </span>
      </figcaption>
    </figure>
  );
}
