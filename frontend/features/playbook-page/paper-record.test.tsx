import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/use-watchlist", () => ({
  useWatchlist: () => ({ phase: "ready", has: () => false, pending: new Set(), count: 0, limit: 25, message: null }),
}));
import { TODAY } from "@/features/playbook/fixtures";
import { PaperLineView } from "@/features/playbook-today/paper-line";
import { TodayActionView } from "@/features/playbook-today/today-action";
import type { PlaybookPaper, PlaybookPaperAccount } from "@/lib/api/playbook-paper";
import { PAPER_NOT_YET, PAPER_OFF, PaperRecord, PaperRecordView, skippedText } from "./paper-record";

const ACCOUNT: PlaybookPaperAccount = {
  id: "site-rule",
  name: "規則追蹤｜照大盤規則",
  mode: "rule",
  label: "照大盤規則",
  started_at: "2026-12-28T01:00:00Z",
  equity: 1_012_345,
  cash: 900_000,
  cash_pct: 88.9,
  total_return_pct: 1.23,
  benchmark_return_pct: null,
  positions: 4,
  working_orders: 0,
  last_fill_at: null,
  buys_filled: 5,
  sells_filled: 1,
  skipped: { no_cash: 2, price_above_slot: 1 },
};
const PAPER: PlaybookPaper = {
  enabled: true,
  slot_pct: 2.5,
  initial_cash: 1_000_000,
  accounts: [ACCOUNT],
  notes: ["每筆投入淨值的 2.5%。"],
};

const view = (data: PlaybookPaper) => renderToStaticMarkup(<PaperRecordView data={data} />);

describe("模擬帳戶實績", () => {
  it("is one muted line when switched off", () => {
    expect(view({ ...PAPER, enabled: false, accounts: [] })).toBe(`<p class="note">${PAPER_OFF}</p>`);
  });

  it("is one muted line before the accounts exist", () => {
    expect(view({ ...PAPER, accounts: [] })).toBe(`<p class="note">${PAPER_NOT_YET}</p>`);
  });

  it("shows a card per account with its figures, the skips in words and the way in", () => {
    const out = view(PAPER);
    for (const text of [
      "照大盤規則",
      "1,012,345",
      "+1.23%",
      "同期加權指數 —",
      "4 檔",
      "買 5／賣 1",
      "現金不足 2 筆",
      "一股就超過單筆金額 1 筆",
      "看明細",
      "每筆投入淨值的 2.5%。",
    ])
      expect(out).toContain(text);
    expect(out).toContain('href="/paper?account=site-rule"');
  });

  it("says so when nothing was skipped", () => {
    expect(skippedText({})).toBe("沒有跳過任何訊號");
  });

  it("keeps the anchor while loading", () => {
    expect(renderToStaticMarkup(<PaperRecord />)).toContain('id="paper-record"');
  });
});

describe("home line", () => {
  const line = (data: PlaybookPaper | null) => renderToStaticMarkup(<PaperLineView data={data} />);

  it("appears only when accounts exist", () => {
    expect(line(null)).toBe("");
    expect(line({ ...PAPER, accounts: [] })).toBe("");
    expect(line({ ...PAPER, enabled: false })).toBe("");
    expect(line(PAPER)).toContain('href="/playbook?tab=record#paper-record"');
  });

  it("sits in the 成績 block of 今日行動", () => {
    const out = renderToStaticMarkup(
      <TodayActionView today={TODAY} holdings={null} paper={<PaperLineView data={PAPER} />} />,
    );
    expect(out.indexOf("看每一筆紀錄")).toBeLessThan(out.indexOf("模擬帳戶實績"));
  });
});
