import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Layer } from "@/features/sentiment/use-sentiment";
import type { LayerView } from "@/features/sentiment/sentiment-model";
import type { RegulatorDailyCounts, RegulatorNotice, RegulatorNoticePage } from "@/lib/api/regulator";
import { RegulatorCardView } from "./regulator-card";
import { StockPenaltiesView } from "./stock-penalties";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);
const layer = <T,>(view: LayerView<T>): Layer<T> => ({ view, reload: () => {} });
const ready = <T,>(data: T) => layer<T>({ phase: "ready", data });

const item = (over: Partial<RegulatorNotice> = {}): RegulatorNotice => ({
  id: "penalty:Penalty:202609240002",
  kind: "penalty",
  kind_label: "裁罰",
  title: "台灣人壽保險股份有限公司核處新臺幣960萬元罰鍰",
  url: "https://www.fsc.gov.tw/ch/home.jsp?id=131&dataserno=202609240002&dtable=Penalty",
  published_on: "2026-09-24",
  first_seen_at: "2026-12-05T01:00:00Z",
  symbols: [],
  ...over,
});

const page = (items: RegulatorNotice[], over: Partial<RegulatorNoticePage> = {}): RegulatorNoticePage => ({
  as_of: "2026-12-05",
  total: items.length,
  limit: 6,
  offset: 0,
  items,
  coverage_from: "2026-12-05",
  ...over,
});

const daily: RegulatorDailyCounts = {
  as_of: "2026-12-05",
  start: "2026-12-04",
  end: "2026-12-05",
  days: [
    { date: "2026-12-04", press: 3, announcement: 1, penalty: 0, interpretation: 2, total: 6 },
    { date: "2026-12-05", press: 0, announcement: 0, penalty: 1, interpretation: 0, total: 1 },
  ],
  totals: {},
};

describe("home block", () => {
  it("lists the newest notices with kind badges and links to the original", () => {
    const out = html(
      <RegulatorCardView
        notices={ready(page([item(), item({ id: "press:News:1", kind: "press", kind_label: "新聞稿", title: "延長公開發行公司申報期限", published_on: "2026-12-03" })]))}
        daily={ready(daily)}
      />,
    );
    expect(out).toContain("主管機關公告");
    expect(out).toContain("僅供閱讀與計數，不是買賣訊號，也不會用於 AI 分析");
    expect(out).toContain("新聞稿");
    expect(out).toContain("裁罰");
    expect(out).toContain("09/24");
    expect(out).toContain('target="_blank"');
    expect(out).toContain('rel="noopener noreferrer"');
    expect(out).toContain("dataserno=202609240002");
    expect(out).toContain("近 2 日：新聞稿 3・重要公告 1・裁罰 1・法令函釋 2");
    expect(out).toContain("本系統自 2026-12-05 起收錄");
  });

  it("never renders a non-http link as a link", () => {
    const out = html(<RegulatorCardView notices={ready(page([item({ url: "javascript:alert(1)" })]))} daily={ready(daily)} />);
    expect(out).not.toContain("javascript:");
    expect(out).not.toContain("<a ");
  });

  it("is omitted entirely when the API has no such route", () => {
    expect(html(<RegulatorCardView notices={layer({ phase: "unavailable" })} daily={layer({ phase: "unavailable" })} />)).toBe("");
  });

  it("shows loading and failure inside the card", () => {
    const loading = html(<RegulatorCardView notices={layer({ phase: "loading" })} daily={layer({ phase: "loading" })} />);
    expect(loading).toContain("主管機關公告載入中");
    const failed = html(<RegulatorCardView notices={layer({ phase: "error", message: "連線逾時" })} daily={layer({ phase: "loading" })} />);
    expect(failed).toContain("連線逾時");
    expect(failed).toContain("重試");
  });

  it("explains an empty list instead of showing a bare box", () => {
    const out = html(<RegulatorCardView notices={ready(page([], { notice: "金管會官方 RSS 自本系統開始讀取的那一天起累積。" }))} daily={ready(daily)} />);
    expect(out).toContain("自本系統開始讀取的那一天起累積");
    expect(out).not.toContain("<ul");
  });
});

describe("stock page penalties", () => {
  it("lists the penalties that name the company", () => {
    const out = html(<StockPenaltiesView layer={ready(page([item({ symbols: ["2330.TW"] })], { total: 8 }))} />);
    expect(out).toContain("標題提及本公司的主管機關裁罰");
    expect(out).toContain("依標題用公司名稱比對");
    expect(out).not.toContain(">主管機關裁罰<");
    expect(out).toContain("台灣人壽保險股份有限公司核處新臺幣960萬元罰鍰");
    expect(out).toContain("另有 7 則較早的紀錄");
  });

  it.each([
    ["loading", { phase: "loading" } as LayerView<RegulatorNoticePage>],
    ["failed", { phase: "error", message: "x" } as LayerView<RegulatorNoticePage>],
    ["unavailable", { phase: "unavailable" } as LayerView<RegulatorNoticePage>],
    ["no penalty", { phase: "ready", data: page([]) } as LayerView<RegulatorNoticePage>],
  ])("draws nothing when %s", (_, view) => {
    expect(html(<StockPenaltiesView layer={layer(view)} />)).toBe("");
  });
});
