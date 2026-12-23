import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ReviewGroup, ReviewSummary } from "@/lib/api/ai-review";
import { GroupTable, ScopeNote, ScoreSummary } from "./scorecard";

const html = (node: React.ReactElement | null) => renderToStaticMarkup(node);

const group = (overrides: Partial<ReviewGroup> = {}): ReviewGroup => ({
  key: "unknown",
  count: 80,
  directional: 72,
  hits: 45,
  hit_rate: 0.625,
  bullish: 40,
  bullish_avg_return_pct: 1.23,
  bearish: 32,
  bearish_avg_return_pct: 0.75,
  directional_excess_count: 35,
  avg_directional_excess_pct: 0.9,
  paired: 36,
  paired_hits: 18,
  paired_hit_rate: 0.5,
  signal_hits: 24,
  signal_hit_rate: 0.667,
  with_levels: 0,
  target_first: 0,
  stop_first: 0,
  ...overrides,
});

/** A group below the threshold: the API sends counts and no percentages. */
const small = (overrides: Partial<ReviewGroup> = {}): ReviewGroup =>
  group({
    count: 9,
    directional: 8,
    hits: 5,
    hit_rate: null,
    bullish: 6,
    bullish_avg_return_pct: null,
    bearish: 2,
    bearish_avg_return_pct: null,
    directional_excess_count: 7,
    avg_directional_excess_pct: null,
    paired: 4,
    paired_hits: 3,
    paired_hit_rate: null,
    signal_hits: 1,
    signal_hit_rate: null,
    ...overrides,
  });

const summary = (overrides: Partial<ReviewSummary> = {}): ReviewSummary => ({
  horizon: 20,
  days: 90,
  total_records: 40,
  scored: 32,
  pending: 6,
  excluded: 2,
  min_samples: 30,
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
    expect(out).toContain("有方向的建議・45／72 筆");
    expect(out).toContain("+1.23%");
    expect(out).toContain("偏多・共 40 筆");
    expect(out).toContain("+0.75%");
    expect(out).toContain("偏空或謹慎，正值代表股價上漲・共 32 筆");
    expect(out).toContain("照 AI 方向操作的超額報酬・共 35 筆"); // not the 72 that took a side
    expect(out).toContain("AI 與量化都有方向・18／36 筆");
    expect(out).toContain("AI 與量化都有方向・24／36 筆");
    expect(out).toContain("已評分 32 筆，等待中 6 筆，未列入 2 筆（回溯日期、資料不足或遇到除權）。");
  });

  it("colours returns by direction, red up and green down", () => {
    const up = html(<ScoreSummary summary={summary()} />);
    expect(up).toContain("stat-value text-up");
    expect(up).not.toContain("text-down");
    const down = html(
      <ScoreSummary summary={summary({
        overall: group({
          bullish_avg_return_pct: -2.5,
          bearish_avg_return_pct: -1,
          avg_directional_excess_pct: -1,
        }),
      })} />,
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

  it("writes only counts, no percentages, for a small sample", () => {
    const out = html(<ScoreSummary summary={summary({ overall: small() })} />);
    expect(out).not.toContain("%");
    expect(out).toContain("5／8 筆");
    expect(out).toContain("6 筆");
    expect(out).toContain("3／4 筆");
    expect(out).toContain("1／4 筆");
    expect(out).toContain("少於 30 筆時只寫筆數");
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
    expect(out).toContain("同批命中率（AI／量化）");
    expect(out).toContain("62.5%");
    expect(out).toContain("（45／72）");
    expect(out).toContain("+1.23%");
    expect(out).toContain("+0.75%");
    expect(out).toContain("+0.90%");
    expect(out).toContain("50.0%／66.7%");
    expect(out).toContain("（36 筆）");
  });

  it("shows counts instead of percentages for a small group", () => {
    const out = html(<GroupTable field="kind" groups={[small({ key: "debate" })]} />);
    expect(out).not.toContain("%");
    expect(out).toContain("5／8 筆");
    expect(out).toContain("6 筆");
    expect(out).toContain("2 筆");
    expect(out).toContain("3／1，共 4 筆");
    expect(out).toContain('<td class="num muted">7 筆</td>'); // the excess counts its own samples
  });

  it("renders nothing for an empty list", () => {
    expect(html(<GroupTable field="kind" groups={[]} />)).toBe("");
  });
});

describe("ScopeNote", () => {
  it("names what is scored and nothing else before the entry/exit page exists", () => {
    const out = html(<ScopeNote views={[{ href: "/" }]} />);
    expect(out).toContain("AI 判讀、多空辯論與交易提案的成績");
    expect(out).not.toMatch(/舊版|進出場/);
    expect(out).not.toContain("<a ");
  });

  it("links to the record tab once the entry/exit page is in the navigation", () => {
    const out = html(<ScopeNote views={[{ href: "/playbook" }]} />);
    expect(out).toContain('href="/playbook?tab=record"');
    expect(out).toContain("不能直接比較");
  });
});
