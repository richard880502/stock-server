import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const session = vi.hoisted(() => ({ user: null as { id: string } | null }));
vi.mock("@/lib/api/session", () => ({ useSession: () => session }));
vi.mock("@/lib/use-watchlist", () => ({
  useWatchlist: () => ({ phase: "ready", has: () => false, pending: new Set(), count: 0, limit: 25, message: null }),
}));

import {
  DISCLAIMER,
  HOLDING_EXIT,
  HOLDING_EXIT_TWO,
  HOLDING_WATCH,
  HOLDINGS,
  TODAY,
  TODAY_ENTER,
  TODAY_FIRST_RUN,
  TODAY_INCOMPLETE,
  TODAY_UNRANKED,
  UNRANKED_NOTE,
} from "@/features/playbook/fixtures";
import { HOLDING_NEEDS_LOGIN } from "@/features/playbook/holding-form";
import type { HoldingItem } from "@/lib/api/playbook";
import { MarketBackground } from "@/features/today/today-view";
import { ENTRY_TITLE, mergeLists, WATCH_TITLE_MARKET_OUT } from "./list-changes";
import { HoldingsList, NOTHING_MARKED } from "./my-stocks";
import { TodayAction, TodayActionView } from "./today-action";

const html = (node: React.ReactElement) => renderToStaticMarkup(node);

const held = (symbol: string, holding: HoldingItem["holding"]): HoldingItem => ({
  ...HOLDINGS.items[0],
  symbol,
  holding,
});

describe("TodayActionView", () => {
  beforeEach(() => {
    session.user = null;
  });

  it("leads with the market rule and what is still missing, then holdings, list, record", () => {
    const out = html(<TodayActionView today={TODAY} />);
    const order = [
      "依 12/23 收盤",
      TODAY.market!.state_text,
      "還差 +6.8%",
      "我的股票",
      WATCH_TITLE_MARKET_OUT,
      "名單每週最後一個交易日收盤後更新。目前名單依 12/18 收盤",
      TODAY.record_line!.text,
      "每 100 次約 47 次賺",
      DISCLAIMER,
    ];
    const at = order.map((text) => out.indexOf(text));
    expect(at.every((index) => index >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
  });

  it("says nothing can be entered while the market is out", () => {
    const out = html(<TodayActionView today={TODAY} />);
    expect(out).toContain("觀察名單");
    expect(out).not.toContain("可進場");
    const wrong = { ...TODAY_ENTER, market: TODAY.market };
    expect(html(<TodayActionView today={wrong} />)).not.toContain("可進場");
  });

  it("titles the list by entry conditions once the market allows and a stock passes", () => {
    const out = html(<TodayActionView today={TODAY_ENTER} />);
    expect(out).toContain(ENTRY_TITLE);
    expect(out).not.toContain("觀察名單");
  });

  it("puts stocks on both lists first and labels new and repeated ones", () => {
    expect(mergeLists(TODAY.lists).map((row) => row.symbol)).toEqual(["2383.TW", "2345.TW"]);
    const out = html(<TodayActionView today={TODAY} />);
    expect(out).toContain("營收驚奇 第 3 名、強勢籌碼 第 6 名");
    expect(out).toContain("連續上榜 3 週（未測試過預測力）");
    expect(out).toContain("本週新上榜");
    expect(out).toContain("加入自選股：2383.TW");
  });

  it("takes the words about the list from the backend", () => {
    const monthly = {
      ...TODAY,
      refresh_text: "名單每月更新一次（10 日後的第一個週檢查日收盤後）。",
      lists: TODAY.lists.map((list) => ({
        ...list,
        entries: list.entries.map((entry) => ({ ...entry, listed_text: "本月新上榜" })),
      })),
    };
    const out = html(<TodayActionView today={monthly} />);
    expect(out).toContain("名單每月更新一次");
    expect(out).toContain("本月新上榜");
    expect(out).not.toMatch(/每週|本週/);
  });

  it("says why a list could not be made instead of calling it empty", () => {
    const out = html(<TodayActionView today={TODAY_UNRANKED} />);
    for (const list of TODAY_UNRANKED.lists) expect(out).toContain(`${list.label}：${UNRANKED_NOTE}`);
    expect(out).not.toContain("目前的名單沒有股票");

    // One list is there, the other is not.
    const mixed = { ...TODAY, lists: [TODAY.lists[0], TODAY_UNRANKED.lists[1]] };
    const both = html(<TodayActionView today={mixed} />);
    expect(both).toContain("2383");
    expect(both).toContain(`強勢籌碼：${UNRANKED_NOTE}`);

    const empty = { ...TODAY, lists: TODAY.lists.map((list) => ({ ...list, entries: [] })) };
    expect(html(<TodayActionView today={empty} />)).toContain("目前的名單沒有股票。");
  });

  it("asks a signed-out visitor to sign in", () => {
    expect(html(<TodayActionView today={TODAY} />)).toContain(HOLDING_NEEDS_LOGIN);
  });

  it("notes incomplete data and the first run", () => {
    expect(html(<TodayActionView today={TODAY_INCOMPLETE} />)).toContain("今天的融資融券還沒公布");
    const first = html(<TodayActionView today={TODAY_FIRST_RUN} />);
    expect(first).toContain("第一次計算中");
    expect(first).not.toContain("觀察名單");
    expect(first).not.toContain("每 100 次約");
  });

  it("keeps a card of its own while loading", () => {
    const out = html(<TodayAction />);
    expect(out).toContain("今日行動");
    expect(out).toContain("skeleton");
  });
});

describe("HoldingsList", () => {
  it("says how to start when nothing is marked", () => {
    expect(html(<HoldingsList items={[]} />)).toContain(NOTHING_MARKED);
  });

  it("says so when no holding has a signal", () => {
    expect(html(<HoldingsList items={[HOLDINGS.items[0]]} />)).toContain("你的 1 檔今天都沒有訊號。");
  });

  it("does not claim 'no signal' for holdings it could not judge", () => {
    const out = html(<HoldingsList items={HOLDINGS.items} />);
    expect(out).toContain("你的 1 檔今天都沒有訊號。");
    expect(out).toContain("有 1 檔目前無法判斷");
  });

  it("lists only holdings with something to do, exits first", () => {
    const out = html(
      <HoldingsList items={[held("2345.TW", HOLDING_WATCH), held("2383.TW", HOLDING_EXIT), HOLDINGS.items[0]]} />,
    );
    expect(out).toContain("規則條件：出場。大盤轉弱（12/22）。");
    expect(out).toContain("留意：名次第 57");
    expect(out.indexOf("規則條件：出場")).toBeLessThan(out.indexOf("留意："));
    expect(out).not.toContain("沒有訊號");
  });
});

describe("exit text", () => {
  it("dates every condition and says what to do once", () => {
    const out = html(<HoldingsList items={[held("2383.TW", HOLDING_EXIT_TWO)]} />);
    expect(out).toContain("大盤轉弱（11/11）、掉出名單（12/11）");
    expect(out.split("規則的做法是")).toHaveLength(2);
  });
});

describe("market background", () => {
  it("is collapsed and mounts nothing until opened", () => {
    const out = html(<MarketBackground />);
    expect(out).toContain("市場背景");
    expect(out).not.toContain("<details open");
    expect(out).not.toContain("card");
  });
});
