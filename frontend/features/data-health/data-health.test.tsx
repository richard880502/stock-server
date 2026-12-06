import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { HealthAlert } from "@/components/health-alert";
import type {
  DatasetHealth,
  HealthProblem,
  HealthReport,
  HealthStatus,
  SourceHealth,
} from "@/lib/api/data-health";
import { cellLabel, ageText, closuresText, formatMoment } from "./format";
import { HealthGrid, Legend } from "./grid";
import { ProblemList } from "./problems";
import { SourceTable } from "./sources";

const html = (node: React.ReactElement | null) => renderToStaticMarkup(node);

const DAYS = ["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07"];

const dataset = (overrides: Partial<DatasetHealth> = {}): DatasetHealth => ({
  key: "market_prices",
  name: "全市場股價日行情",
  group: "全市場行情與籌碼",
  origin: "證交所、櫃買中心",
  cadence: "daily",
  cadence_note: "每個交易日 19:00 後",
  level: "ok",
  latest_date: "2026-12-04",
  age_sessions: 0,
  lag_unit: "session",
  latest_period: null,
  disabled: false,
  missing_run: 0,
  missing_since: null,
  latest_count: 1949,
  normal_count: 1962,
  note: null,
  days: [
    { day: "2026-12-03", status: "complete", count: 1959 },
    { day: "2026-12-04", status: "partial", count: 700 },
    { day: "2026-12-05", status: "not_expected", count: 0 },
    { day: "2026-12-06", status: "not_expected", count: 0 },
    { day: "2026-12-07", status: "missing", count: 0 },
  ],
  ...overrides,
});

const problem = (overrides: Partial<HealthProblem> = {}): HealthProblem => ({
  key: "ptt_stock",
  name: "PTT 股票板（群眾面）",
  level: "alert",
  since: "2026-12-01",
  missed: 2,
  message: "PTT 股票板（群眾面）：從 12-01 起，連續 2 個應有資料的日子沒有收到",
  ...overrides,
});

const report = (overrides: Partial<HealthReport> = {}): HealthReport => ({
  as_of: "2026-12-07T12:00:00+08:00",
  days: DAYS,
  overall: "alert",
  overall_label: "異常",
  summary: "有 1 項資料已經中斷或逾期，請盡快檢查。",
  problems: [problem()],
  datasets: [dataset()],
  sources: [],
  inferred_closures: [],
  ...overrides,
});

const source = (overrides: Partial<SourceHealth> = {}): SourceHealth => ({
  key: "ptt_stock",
  name: "PTT 股票板",
  mode: "requests",
  cap: 120,
  cap_note: "每天請求上限",
  blocked_now: true,
  blocked_until: "2026-12-06T01:50:00+08:00",
  note: null,
  days: [
    { day: "2026-12-06", requests: 22, blocked: 1, errors: 0, records: null },
    { day: "2026-12-07", requests: 33, blocked: 0, errors: 2, records: null },
  ],
  ...overrides,
});

describe("HealthGrid", () => {
  it("has a row per dataset and a column per day, with a text alternative in every cell", () => {
    const out = html(<HealthGrid datasets={[dataset()]} days={DAYS} />);
    expect(out).toContain("全市場股價日行情");
    expect(out).toContain("12/03");
    expect(out).toContain("全市場行情與籌碼");
    expect(out.match(/class="dh-cell"/g)).toHaveLength(5);
    expect(out).toContain("全市場股價日行情，2026-12-03（週四）：已收齊，1,959 筆");
    expect(out).toContain("2026-12-04（週五）：只收到一部分，700 筆");
    expect(out).toContain("2026-12-07（週一）：沒收到");
  });

  it("marks each status with its own mark and attribute, not colour alone", () => {
    const out = html(<HealthGrid datasets={[dataset()]} days={DAYS} />);
    for (const [status, mark] of [
      ["complete", "✓"],
      ["partial", "△"],
      ["missing", "✕"],
      ["not_expected", "·"],
    ]) {
      expect(out).toContain(`data-status="${status}"`);
      expect(out).toContain(`aria-hidden="true">${mark}</span>`);
    }
  });

  it("treats a day the dataset has no cell for as not expected", () => {
    const sparse = dataset({ days: [] });
    const out = html(<HealthGrid datasets={[sparse]} days={DAYS} />);
    expect(out.match(/data-status="not_expected"/g)).toHaveLength(5);
  });

  it("scrolls sideways inside a labelled, focusable region", () => {
    const out = html(<HealthGrid datasets={[dataset()]} days={DAYS} />);
    expect(out).toContain('class="dh-grid-wrap"');
    expect(out).toContain('tabindex="0"');
    expect(out).toContain("可左右捲動");
  });

  it("starts a new group header when the group changes", () => {
    const out = html(
      <HealthGrid
        datasets={[dataset(), dataset({ key: "tdcc", name: "集保戶股權分散表", group: "財報、營收與持股結構" })]}
        days={DAYS}
      />,
    );
    expect(out).toContain("財報、營收與持股結構");
    expect(out.match(/class="dh-group"/g)).toHaveLength(2);
  });
});

describe("Legend", () => {
  it("explains every status in words", () => {
    const out = html(<Legend />);
    for (const text of ["已收齊", "只收到一部分", "沒收到", "還在等", "不需要"]) {
      expect(out).toContain(text);
    }
  });
});

describe("ProblemList", () => {
  it("leads with the verdict and lists each problem with how many days were missed", () => {
    const out = html(<ProblemList report={report()} />);
    expect(out).toContain("異常");
    expect(out).toContain("有 1 項資料已經中斷或逾期");
    expect(out).toContain("連續 2 個應有資料的日子沒有收到");
    expect(out).toContain("已漏 2 個");
  });

  it("says all is well without a list when nothing is wrong", () => {
    const out = html(
      <ProblemList report={report({ overall: "ok", summary: "所有資料集都按時收到，沒有發現缺漏。", problems: [] })} />,
    );
    expect(out).toContain("正常");
    expect(out).not.toContain("dh-problems");
  });

  it("does not claim missed days for a source problem", () => {
    const out = html(<ProblemList report={report({ problems: [problem({ missed: 0, level: "watch" })] })} />);
    expect(out).not.toContain("已漏");
    expect(out).toContain("留意");
  });
});

describe("SourceTable", () => {
  it("shows today's requests against the cap, with blocks and failures", () => {
    const out = html(<SourceTable sources={[source()]} />);
    expect(out).toContain("PTT 股票板");
    expect(out).toContain(">33<");
    expect(out).toContain(">120<");
    expect(out).toContain("被擋，到 12/06 01:50 前暫停");
  });

  it("shows a dash for a figure that is not recorded and counts records for the rest", () => {
    const records = source({
      key: "twse_official",
      name: "證交所（TWSE）",
      mode: "records",
      cap: null,
      blocked_now: false,
      blocked_until: null,
      days: [{ day: "2026-12-07", requests: null, blocked: null, errors: null, records: 12 }],
    });
    const out = html(<SourceTable sources={[records]} />);
    expect(out).toContain("12");
    expect(out).toContain("筆紀錄");
    expect(out).toContain("—");
    expect(out).toContain("看不到被擋與失敗的次數");
  });
});

describe("HealthAlert", () => {
  const status = (overall: HealthStatus["overall"]): HealthStatus => ({
    as_of: "2026-12-07T12:00:00+08:00",
    overall,
    overall_label: overall,
    summary: "有 1 項資料已經中斷或逾期，請盡快檢查。",
    problem_count: 1,
    problems: [],
  });

  it("appears only when the status is 異常", () => {
    expect(html(<HealthAlert status={status("alert")} />)).toContain("資料異常");
    expect(html(<HealthAlert status={status("alert")} />)).toContain('href="/data-health"');
    expect(html(<HealthAlert status={status("watch")} />)).toBe("");
    expect(html(<HealthAlert status={status("ok")} />)).toBe("");
    expect(html(<HealthAlert status={null} />)).toBe("");
  });
});

describe("format helpers", () => {
  it("words the freshness of a dataset", () => {
    expect(ageText(0, "2026-12-04")).toBe("最新");
    expect(ageText(3, "2026-12-01")).toBe("落後 3 個交易日");
    expect(ageText(null, null)).toBe("還沒有資料");
  });

  it("counts periodic datasets in periods and prints nothing when up to date", () => {
    expect(ageText(2, "2026-09-30", "period")).toBe("落後 2 期");
    expect(ageText(0, "2026-10-31", "period")).toBe("");
    expect(ageText(null, null, "period")).toBe("還沒有資料");
  });

  it("lists inferred closures in one line", () => {
    expect(closuresText(["2026-10-23", "2026-11-02"])).toBe("推定休市：10/23、11/02");
    expect(closuresText([])).toBe("");
  });

  it("shows a switched-off dataset as 已停用 without an age", () => {
    const off = dataset({
      disabled: true,
      latest_date: null,
      age_sessions: null,
      days: DAYS.map((day) => ({ day, status: "disabled" as const, count: 0 })),
    });
    const out = html(<HealthGrid datasets={[off]} days={DAYS} />);
    expect(out).toContain("已停用");
    expect(out).not.toContain("還沒有資料");
    expect(html(<HealthGrid datasets={[dataset({ cadence: "monthly", lag_unit: "period", age_sessions: 0 })]} days={DAYS} />)).not.toContain("最新");
    expect(html(<HealthGrid datasets={[dataset({ cadence: "monthly", lag_unit: "period", age_sessions: 1 })]} days={DAYS} />)).toContain("落後 1 期");
  });

  it("labels a missing cell without a row count", () => {
    expect(cellLabel("X", "2026-12-07", "missing", 0)).toBe("X，2026-12-07（週一）：沒收到");
  });

  it("formats an instant in Taipei time", () => {
    expect(formatMoment("2026-12-05T17:50:00Z")).toBe("12/06 01:50");
    expect(formatMoment(null)).toBe("—");
  });
});
