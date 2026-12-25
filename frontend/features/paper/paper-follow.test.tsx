import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const env = vi.hoisted(() => ({
  search: "",
  stored: null as string | null,
  data: {} as Record<string, unknown>,
}));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(env.search),
  useRouter: () => ({ replace: () => {} }),
}));
vi.mock("@/lib/safe-storage", () => ({ readStorage: () => env.stored, writeStorage: () => {} }));
vi.mock("@/lib/dashboard-context", () => ({ useDashboard: () => ({ recentSymbols: [] }) }));
vi.mock("@/lib/live-quotes", () => ({ useLiveQuotes: () => ({ quotes: new Map() }) }));
// Static markup runs no effects: answer every request by the first part of its key.
vi.mock("./use-paper-data", () => ({
  usePolled: (key: string | null) => ({
    data: key === null ? null : (env.data[key.split("|")[0]] ?? null),
    loading: false,
    stale: false,
    error: null,
    reload: () => {},
  }),
  usePagedList: () => ({
    items: [],
    hasMore: false,
    loading: false,
    loadingMore: false,
    error: null,
    loadMore: () => {},
    reload: () => {},
  }),
}));

import { chooseAccount } from "@/features/proposals/proposal-math";
import { paperSummary } from "@/features/today/today-model";
import type { AccountSummary, Order } from "@/lib/api/paper";
import { accountMenuItems, SITE_HEADING } from "./account-header";
import { OrdersTable } from "./orders-panel";
import { PaperPage } from "./paper-page";
import { ACCOUNT_MAIN, ACCOUNT_SECOND, DETAIL_MAIN, ORDER_REJECTED, ORDER_WORKING } from "./paper-fixtures";
import { ruleEmptyText, selectAccount } from "./paper-math";
import { ORIGIN_LABEL } from "./performance-math";
import { PositionsTable } from "./positions-table";

const SITE: AccountSummary = {
  ...ACCOUNT_MAIN,
  id: "site-rule",
  name: "規則追蹤｜照大盤規則",
  follow: { rulebook_id: "quarter_line_lists", mode: "rule", label: "照大盤規則" },
  read_only: true,
};
// The site account first: no default may depend on the API's ordering.
const LIST = [SITE, ACCOUNT_MAIN, ACCOUNT_SECOND];

describe("default account", () => {
  it("is never a read-only one", () => {
    expect(selectAccount(LIST, null, null)?.id).toBe("acc-main");
    expect(selectAccount(LIST, null, "gone")?.id).toBe("acc-main");
    expect(selectAccount([SITE], null, null)).toBeNull();
    expect(chooseAccount(LIST, null)?.id).toBe("acc-main");
    expect(chooseAccount(LIST, "site-rule")?.id).toBe("acc-main");
    expect(chooseAccount([SITE], "site-rule")).toBeNull();
    expect(paperSummary(LIST)).toMatchObject({ id: "acc-main", accountCount: 2 });
    expect(paperSummary([SITE])).toBeNull();
  });

  it("keeps the stored choice, and ?account= wins over it", () => {
    expect(selectAccount(LIST, null, "acc-day")?.id).toBe("acc-day");
    expect(selectAccount(LIST, "site-rule", "acc-day")?.id).toBe("site-rule");
    expect(selectAccount(LIST, "nope", "acc-day")?.id).toBe("acc-day");
  });
});

describe("account switcher", () => {
  const items = (max: number) => accountMenuItems(LIST, "acc-main", max, { onSelect: () => {}, onNew: () => {} });
  const texts = (max: number) =>
    items(max).map((item) => (item === "separator" ? "-" : "heading" in item ? item.heading : item.label));

  it("lists site accounts under their divider, after the user's own", () => {
    expect(texts(3)).toEqual(["主帳戶", "當沖練習", "-", SITE_HEADING, "照大盤規則", "-", "新增帳戶"]);
  });

  it("counts only the user's own accounts against the cap", () => {
    expect(texts(3).at(-1)).toBe("新增帳戶");
    expect(texts(2).at(-1)).toBe("新增帳戶（已達 2 個上限）");
  });
});

describe("paper page", () => {
  const WRITE_CONTROLS = [">下單<", "帳戶選項", "AI 提案", "加碼", 'aria-label="賣出', "paper-ticket-col", "paper-fab"];

  beforeEach(() => {
    env.search = "";
    env.stored = null;
    env.data = {
      accounts: { accounts: LIST, max_accounts: 3 },
      detail: { ...DETAIL_MAIN, id: "site-rule" },
      working: [{ ...ORDER_WORKING, source: "playbook" }],
    };
  });

  const page = () => renderToStaticMarkup(<PaperPage />);

  it("opens the user's own first account with its write controls and no banner", () => {
    env.data.detail = DETAIL_MAIN;
    const out = page();
    expect(out).toContain("主帳戶");
    expect(out).not.toContain("規則追蹤帳戶（唯讀）");
    for (const text of [">下單<", "帳戶選項", "AI 提案", "加碼", "取消"]) expect(out).toContain(text);
  });

  it("shows a linked read-only account with a banner and no write control", () => {
    env.search = "account=site-rule";
    env.stored = "acc-day";
    const out = page();
    for (const text of ["規則追蹤帳戶（唯讀）", "沒有人手動操作", "模式：照大盤規則", "淨值的 2.25%", "開盤附近"])
      expect(out).toContain(text);
    for (const control of WRITE_CONTROLS) expect(out).not.toContain(control);
    expect(out).not.toContain(">取消<");
    expect(out).toContain("paper-layout read-only");
    // Holdings and the working order are still there to read.
    expect(out).toContain("台積電");
    expect(out).toContain("paper-rule-badge");
  });

  it("uses the sizing the server reports", () => {
    env.search = "account=site-rule";
    env.data["playbook-paper"] = { slot_pct: 4 };
    expect(page()).toContain("淨值的 4%");
  });

  it("never tells a read-only account to place an order", () => {
    env.search = "account=site-rule";
    const idle = { ...DETAIL_MAIN, ...SITE, positions: [], working_orders: 0, cash: SITE.initial_cash };
    env.data.detail = idle;
    const out = page();
    expect(out).toContain(ruleEmptyText(idle));
    expect(out).toContain("規則還沒有買進");
    expect(out).not.toContain("下單區");
    // The figures of the detail decide, not the older ones of the account list.
    env.data.detail = { ...idle, working_orders: 2 };
    expect(page()).toContain("委託還在等成交");
    expect(page()).not.toContain("規則還沒有買進");
  });

  it("still offers to create an account to someone who only has the site's", () => {
    env.data = { accounts: { accounts: [SITE], max_accounts: 3 } };
    expect(page()).toContain("開始模擬交易");
    env.search = "account=site-rule";
    expect(page()).toContain("規則追蹤帳戶（唯讀）");
  });
});

describe("orders of the rules", () => {
  it("does not say the rules have done nothing once they have ordered or traded", () => {
    const idle = { ...SITE, working_orders: 0, cash: SITE.initial_cash };
    expect(ruleEmptyText({ ...idle, working_orders: 3 })).toBe("規則已經下單，委託還在等成交。");
    expect(ruleEmptyText({ ...idle, cash: SITE.initial_cash + 1234 })).toContain("都已賣出");
  });

  it("badges them 規則 and keeps the reject reason", () => {
    const order: Order = { ...ORDER_REJECTED, source: "playbook" };
    const out = renderToStaticMarkup(<OrdersTable orders={[order]} mode="done" readOnly />);
    expect(out).toMatch(/paper-rule-badge[^>]*>規則</);
    expect(out).toContain(ORDER_REJECTED.reject_reason as string);
    expect(ORIGIN_LABEL.playbook).toBe("規則");
  });

  it("shows a status instead of 取消 on a read-only working order", () => {
    const out = renderToStaticMarkup(<OrdersTable orders={[ORDER_WORKING]} mode="working" readOnly />);
    expect(out).not.toContain("取消");
    expect(out).toContain("狀態");
  });

  it("words the empty state for the mode", () => {
    const idle = { ...SITE, working_orders: 0, cash: SITE.initial_cash };
    expect(ruleEmptyText(idle)).toContain("大盤規則目前空手");
    expect(ruleEmptyText({ ...idle, follow: { rulebook_id: "x", mode: "ignore_gate", label: "" } })).not.toContain("大盤");
    const out = renderToStaticMarkup(
      <PositionsTable positions={[]} loading={false} stale={false} onTrade={() => {}} readOnlyEmpty={ruleEmptyText(SITE)} />,
    );
    expect(out).not.toContain("下單區");
  });
});
