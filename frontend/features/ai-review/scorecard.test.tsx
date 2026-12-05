import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ReviewGroup, ReviewSummary } from "@/lib/api/ai-review";
import { GroupTable, ScoreSummary } from "./scorecard";

const html = (node: React.ReactElement | null) => renderToStaticMarkup(node);

const group = (overrides: Partial<ReviewGroup> = {}): ReviewGroup => ({
  key: "unknown",
  count: 8,
  directional: 8,
  hits: 5,
  hit_rate: 0.625,
  avg_return_pct: 1.23,
  avg_excess_pct: 0.4,
  avg_directional_excess_pct: 0.9,
  signal_directional: 6,
  signal_hits: 4,
  signal_hit_rate: 0.667,
  with_levels: 0,
  target_first: 0,
  stop_first: 0,
  ...overrides,
});

const summary = (overrides: Partial<ReviewSummary> = {}): ReviewSummary => ({
  horizon: 20,
  days: 90,
  total_records: 40,
  scored: 32,
  pending: 6,
  excluded: 2,
  overall: group(),
  by_kind: [],
  by_prompt_version: [],
  by_regime: [],
  by_stance: [],
  ...overrides,
});

describe("ScoreSummary", () => {
  it("shows the headline figures and the counts line", () => {
    const out = html(<ScoreSummary summary={summary()} />);
    expect(out).toContain("整體成績");
    expect(out).toContain("近 90 天・20 個交易日後");
    expect(out).toContain("方向命中率");
    expect(out).toContain("62.5%");
    expect(out).toContain("5／8 筆有方向的建議");
    expect(out).toContain("+1.23%");
    expect(out).toContain("共 8 筆");
    expect(out).toContain("照 AI 方向操作的超額報酬");
    expect(out).toContain("同一批樣本，4／6 筆");
    expect(out).toContain("已評分 32 筆，等待中 6 筆，未列入 2 筆（回溯日期、資料不足或遇到除權）。");
  });

  it("colours returns by direction, red up and green down", () => {
    const up = html(<ScoreSummary summary={summary()} />);
    expect(up).toContain("stat-value text-up");
    expect(up).not.toContain("text-down");
    const down = html(
      <ScoreSummary summary={summary({ overall: group({ avg_return_pct: -2.5, avg_excess_pct: -1 }) })} />,
    );
    expect(down).toContain("−2.50%");
    expect(down).toContain("stat-value text-down");
  });

  it("shows the 目標價 stat only when some advice set a stop or target", () => {
    expect(html(<ScoreSummary summary={summary()} />)).not.toContain("先到目標價");
    const out = html(
      <ScoreSummary
        summary={summary({ overall: group({ with_levels: 5, target_first: 3, stop_first: 2 }) })}
      />,
    );
    expect(out).toContain("先到目標價");
    expect(out).toContain("3 筆");
    expect(out).toContain("先到停損 2 筆，共 5 筆有設價位");
  });

  it("explains the wait when nothing is scored yet", () => {
    const out = html(<ScoreSummary summary={summary({ scored: 0, pending: 6 })} />);
    expect(out).toContain("還沒有可以評分的建議");
    expect(out).toContain("要等 20 個交易日過完才會有第一批成績。目前有 6 筆等待中。");
    expect(out).not.toContain("方向命中率");
    expect(out).not.toContain("stat-grid");
    expect(out).toContain("已評分 0 筆，等待中 6 筆，未列入 2 筆");
  });
});

describe("GroupTable", () => {
  it("renders translated labels for every group field", () => {
    expect(html(<GroupTable field="kind" groups={[group({ key: "debate" })]} />)).toContain("多空辯論");
    expect(html(<GroupTable field="regime" groups={[group({ key: "risk_off" })]} />)).toContain("風險趨避");
    expect(html(<GroupTable field="stance" groups={[group({ key: "unknown" })]} />)).toContain("未標示");
    expect(html(<GroupTable field="kind" groups={[group({ key: "debate" })]} />)).toContain("依建議類型");
  });

  it("shows the sample size, the hit detail and the returns", () => {
    const out = html(<GroupTable field="kind" groups={[group({ key: "debate" })]} />);
    expect(out).toContain("樣本數");
    expect(out).toContain("量化訊號命中率");
    expect(out).toContain("62.5%");
    expect(out).toContain("（5／8）");
    expect(out).toContain("+1.23%");
    expect(out).toContain("+0.40%");
    expect(out).toContain("66.7%");
  });

  it("shows an em dash for a missing rate", () => {
    const out = html(
      <GroupTable field="kind" groups={[group({ key: "debate", hit_rate: null, avg_return_pct: null })]} />,
    );
    expect(out).toContain("—");
    expect(out).toContain("（5／8）");
  });

  it("renders nothing for an empty list", () => {
    expect(html(<GroupTable field="kind" groups={[]} />)).toBe("");
  });
});
