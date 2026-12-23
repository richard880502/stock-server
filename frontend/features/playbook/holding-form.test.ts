import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

vi.mock("@/lib/api/session", () => ({ useSession: () => ({ user: null }) }));

import { parseHolding } from "./holding-form";
import { afterFailure, viewOf } from "./use-playbook";

describe("parseHolding", () => {
  it("reads a date and an optional cost", () => {
    expect(parseHolding("2026-12-01", " ")).toEqual({ input: { entry_date: "2026-12-01", cost_price: null } });
    expect(parseHolding("2026-12-01", "1,234.5")).toEqual({
      input: { entry_date: "2026-12-01", cost_price: 1234.5 },
    });
  });

  it("needs a date", () => {
    expect(parseHolding("", "100")).toEqual({ error: "請填買進日" });
  });

  it.each(["12-3", "abc", "0", "-5", "1e3", "1.2.3"])("refuses the cost %s instead of dropping it", (cost) => {
    expect(parseHolding("2026-12-01", cost)).toHaveProperty("error");
  });
});

describe("resource states", () => {
  const shown = { key: "a", data: 1, error: null };

  it("keeps the data on screen, with the error, when fetching the same key again fails", () => {
    const state = afterFailure(shown, "a", new Error("斷線"));
    expect(viewOf(state, "a")).toMatchObject({ data: 1, error: { message: "斷線" }, loading: false });
  });

  it("offers another key's data only as the previous answer", () => {
    expect(viewOf(shown, "b")).toEqual({ data: null, error: null, loading: true, previous: 1 });
    const failed = afterFailure(shown, "b", new ApiError("不行", 403));
    expect(viewOf(failed, "b")).toMatchObject({ data: null, error: { status: 403 }, previous: null });
  });
});
