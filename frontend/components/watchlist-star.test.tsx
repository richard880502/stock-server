import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/use-watchlist", () => ({
  useWatchlist: () => ({
    phase: "ready",
    message: null,
    count: 1,
    limit: 25,
    pending: new Set<string>(),
    has: () => true,
    setMember: async () => ({ ok: true }),
  }),
}));

import { WatchlistStar } from "./watchlist-star";

const buttonClass = (markup: string) => markup.match(/<button[^>]*class="([^"]*)"/)?.[1] ?? "";

describe("WatchlistStar", () => {
  it("is a small button by default, to sit with other small actions", () => {
    expect(buttonClass(renderToStaticMarkup(<WatchlistStar symbol="2330.TW" />)).split(" ")).toEqual([
      "button",
      "small",
      "star-button",
    ]);
  });

  it("matches full-size buttons when asked", () => {
    const markup = renderToStaticMarkup(<WatchlistStar symbol="2330.TW" size="regular" />);
    expect(buttonClass(markup).split(" ")).toEqual(["button", "star-button"]);
    expect(markup).toContain("移出自選股");
  });
});
