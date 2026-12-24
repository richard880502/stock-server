import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PLAYBOOK_STATUS_LABEL, type PlaybookVerdict } from "@/lib/api/playbook";

const session = vi.hoisted(() => ({ user: null as { id: string } | null }));
vi.mock("@/lib/api/session", () => ({ useSession: () => session }));

import { VERDICTS } from "./fixtures";
import { HOLDING_NEEDS_LOGIN } from "./holding-form";
import { OddsLine } from "./odds-line";
import { PAST_DATE_NOTE, RELOAD_FAILED, VerdictCard } from "./verdict-card";

const html = (verdict: PlaybookVerdict, pastDate = false) =>
  renderToStaticMarkup(<VerdictCard verdict={verdict} pastDate={pastDate} />);

/** A win rate as a number: "每 100 次約 47 次賺" or "勝率…47%". */
const WIN_RATE = /每 100 次約|勝率[^。<]{0,8}\d+%/;

describe("VerdictCard", () => {
  beforeEach(() => {
    session.user = null;
  });

  it("shows status in words, the headline, the dates and the short record first", () => {
    const out = html(VERDICTS.wait);
    const order = ["等待", VERDICTS.wait.headline, "依 12/23 收盤 · 規則 v1 · 名單依 12/18", "每 100 次約 47 次賺", "檢查表"];
    const at = order.map((text) => out.indexOf(text));
    expect(at.every((index) => index >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
  });

  it.each(Object.entries(VERDICTS))("words the status and carries the disclaimer: %s", (_name, verdict) => {
    const out = html(verdict);
    expect(out).toContain(PLAYBOOK_STATUS_LABEL[verdict.status]);
    expect(out).toContain(verdict.disclaimer);
  });

  it("does not count zero days left on the last day the list is valid", () => {
    const on = (sessions_left: number) =>
      html({ ...VERDICTS.enter, entry: { ...VERDICTS.enter.entry, sessions_left } });
    expect(on(2)).toContain("還剩 2 個交易日");
    expect(on(0)).toContain("有效到 12/25（最後一個有效日）");
    expect(on(0)).not.toContain("還剩 0");
  });

  it.each(Object.values(VERDICTS).filter((verdict) => verdict.odds === null))(
    "shows no win rate without odds: $symbol $odds_state",
    (verdict) => {
      expect(html(verdict)).not.toMatch(WIN_RATE);
    },
  );

  it("says the record is still being computed", () => {
    expect(html(VERDICTS.computing)).toContain("歷史勝率計算中");
  });

  it.each(["short", "full"] as const)("never shows a win rate alone (%s)", (variant) => {
    const out = renderToStaticMarkup(
      <OddsLine odds={VERDICTS.wait.odds} state="ready" statsChecked={false} variant={variant} />,
    );
    for (const text of ["次賺", "比", "平均每次 +2.1%", "中位數 −0.8%", "1,240 筆", "尚未與研究對帳"]) {
      expect(out).toContain(text);
    }
  });

  it("says how long a trade is usually held, and only that is left out when unknown", () => {
    const odds = VERDICTS.wait.odds!;
    const line = (median_sessions: number) =>
      renderToStaticMarkup(<OddsLine odds={{ ...odds, median_sessions }} state="ready" statsChecked />);
    expect(line(5.4)).toContain("中位數 −0.8%｜通常持有約 5 個交易日");
    const unknown = line(undefined as unknown as number);
    expect(unknown).not.toContain("通常持有");
    expect(unknown).toContain("每 100 次約 47 次賺");
  });

  it("lists the other group, the years and the range, hiding an incomplete year's numbers", () => {
    const out = html(VERDICTS.wait);
    expect(out).toContain("<h4>大盤空手時仍照名單買</h4>");
    expect(out).toContain("43%–51%");
    expect(out).toContain("最差一筆 −41%");
    expect(out).toContain("4 筆，沒有賺與賠兩邊的交易可比");
  });

  it("marks reference prices as outside the win rate", () => {
    const out = html(VERDICTS.wait);
    expect(out).toContain("參考，不是規則的一部分，未計入勝率");
    expect(out).toContain("18,600 元");
  });

  it("asks a signed-out visitor to sign in, and gives a signed-in one the form", () => {
    expect(html(VERDICTS.wait)).toContain(HOLDING_NEEDS_LOGIN);
    expect(html(VERDICTS.wait)).not.toContain('type="date"');
    session.user = { id: "u1" };
    expect(html(VERDICTS.wait)).toContain('type="date"');
    expect(html(VERDICTS.etf)).not.toContain("我有持有");
  });

  it("shows a triggered exit for a holder", () => {
    session.user = { id: "u1" };
    const out = html(VERDICTS.exitTriggered);
    expect(out).toContain("大盤轉弱（12/22）");
    expect(out).toContain("已觸發");
    expect(out).toContain("2026-12-22 大盤轉弱");
    expect(out).toContain("歷史勝率不適用");
    expect(out).toContain("已賣出");
  });

  it("does not call anything triggered on a held ETF", () => {
    session.user = { id: "u1" };
    const out = html(VERDICTS.etfHolding);
    expect(out).toContain("續抱");
    expect(out).toContain("ETF 不在規則範圍");
    expect(out).not.toContain("已觸發");
  });

  it("says that a saved change is not on screen yet when fetching again failed", () => {
    expect(html(VERDICTS.holding)).not.toContain(RELOAD_FAILED);
    const out = renderToStaticMarkup(<VerdictCard verdict={VERDICTS.holding} reloadError="連線逾時" />);
    expect(out).toContain(RELOAD_FAILED);
    expect(out).toContain("連線逾時");
    expect(out).toContain("重試");
  });

  it("prints a tiny loss as zero, and voided trades only when there are some", () => {
    const line = (changes: object) =>
      renderToStaticMarkup(
        <OddsLine odds={{ ...VERDICTS.wait.odds!, ...changes }} state="ready" statsChecked variant="full" />,
      );
    expect(line({ median_pct: -0.02 })).toContain("中位數 0%");
    expect(line({})).not.toContain("作廢");
    expect(line({ void: 3 })).toContain("作廢 3 筆");
  });

  it("notes that it does not follow a past date", () => {
    expect(html(VERDICTS.wait)).not.toContain(PAST_DATE_NOTE);
    expect(html(VERDICTS.wait, true)).toContain(PAST_DATE_NOTE);
  });
});
