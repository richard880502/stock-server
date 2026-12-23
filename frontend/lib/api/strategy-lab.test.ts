import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, RateLimitError } from "./errors";
import { submitRun } from "./strategy-lab";

const answer = (status: number, body: unknown) => {
  const fetch = vi.fn(async (...args: [string, RequestInit]) => {
    void args;
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
};
afterEach(() => vi.unstubAllGlobals());

describe("submitRun", () => {
  it("posts the rules and returns the run", async () => {
    const fetch = answer(200, { id: "r1" });
    expect(await submitRun({ sort: "surprise" })).toEqual({ id: "r1" });
    expect(JSON.parse(String(fetch.mock.calls[0][1].body))).toEqual({ spec: { sort: "surprise" } });
  });

  it("joins the list of problems of a 422", async () => {
    answer(422, { detail: ["top_n 太大", "缺少 sort"] });
    const error = await submitRun({}).catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 422, message: "top_n 太大；缺少 sort" });
  });

  it("keeps the server's own words for a 429", async () => {
    answer(429, { detail: "你已經有 3 個策略在排隊或回測中" });
    const error = await submitRun({}).catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(RateLimitError);
    expect((error as Error).message).toContain("3 個策略");
  });
});
