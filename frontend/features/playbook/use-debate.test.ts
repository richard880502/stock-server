import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, RateLimitError } from "@/lib/api/errors";
import type { PlaybookDebate } from "@/lib/api/playbook";
import { DEBATE_DONE, DEBATE_FAILED, DEBATE_RUNNING } from "./fixtures";
import { CLOSED_DETAIL, createDebateStore, POLL_LIMIT_MS, POLL_MS, problemOf } from "./use-debate";

/** A store whose GET answers `answers` in turn, repeating the last one. */
function storeFor(answers: (PlaybookDebate | null | Error)[], start = async () => DEBATE_RUNNING) {
  const get = vi.fn(async () => {
    const answer = answers.length > 1 ? answers.shift()! : answers[0];
    if (answer instanceof Error) throw answer;
    return answer;
  });
  const post = vi.fn(start);
  return { store: createDebateStore("2383.TW", { get, start: post }), get, post };
}

const closed = new ApiError(CLOSED_DETAIL, 503);

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("opening", () => {
  it("only reads on connect", async () => {
    const { store, get, post } = storeFor([null]);
    await store.connect();
    expect(store.getSnapshot()).toMatchObject({ open: true, loaded: true, debate: null });
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    expect(get).toHaveBeenCalledTimes(1);
    expect(post).not.toHaveBeenCalled();
  });

  it.each([closed, new ApiError("壞了", 500), new Error("斷線")])("stays with the old debate on %s", async (error) => {
    const { store } = storeFor([error]);
    await store.connect();
    expect(store.getSnapshot().open).toBe(false);
  });
});

describe("polling", () => {
  it("reads every 3 seconds until done, then stops", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING, DEBATE_RUNNING, DEBATE_DONE]);
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(store.getSnapshot().debate?.status).toBe("done");
    await vi.advanceTimersByTimeAsync(POLL_MS * 5);
    expect(get).toHaveBeenCalledTimes(3);
  });

  it("follows a started run and stops when it fails", async () => {
    const { store, get, post } = storeFor([null, DEBATE_FAILED]);
    await store.connect();
    await store.start();
    await vi.advanceTimersByTimeAsync(POLL_MS * 4);
    expect(post).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledTimes(2);
    expect(store.getSnapshot().debate?.status).toBe("failed");
  });

  it("goes on after a failed read, and stops when the panel leaves", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING, new Error("斷線"), DEBATE_RUNNING]);
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(get).toHaveBeenCalledTimes(3);
    store.disconnect();
    await vi.advanceTimersByTimeAsync(POLL_MS * 5);
    expect(get).toHaveBeenCalledTimes(3);
  });

  it("resumes a running debate when connected again", async () => {
    const { store } = storeFor([DEBATE_RUNNING]);
    await store.connect();
    store.disconnect();
    await store.connect();
    expect(store.getSnapshot().debate?.status).toBe("running");
    store.disconnect();
  });

  it("gives up after about ten minutes, and can look again", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING]);
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_LIMIT_MS + POLL_MS);
    expect(store.getSnapshot().timedOut).toBe(true);
    const calls = get.mock.calls.length;
    await vi.advanceTimersByTimeAsync(POLL_MS * 5);
    expect(get).toHaveBeenCalledTimes(calls);
    await store.refresh();
    expect(store.getSnapshot().timedOut).toBe(false);
    store.disconnect();
  });
});

describe("a refused start", () => {
  it.each([
    [new RateLimitError("今日 AI 次數已用完"), "quota"],
    [new ApiError("這檔現在不能辯論", 409), "unavailable"],
    [new ApiError("LLM is not configured: no key", 503), "llm"],
    [closed, "closed"],
    [new ApiError("找不到這檔", 404), "other"],
  ] as const)("is told apart: %s", (error, kind) => {
    expect(problemOf(error)).toEqual({ kind, message: error.message });
  });

  it("keeps the panel open with the reason", async () => {
    const { store } = storeFor([null], async () => {
      throw new RateLimitError("今日 AI 次數已用完");
    });
    await store.connect();
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ open: true, sending: false, problem: { kind: "quota" } });
  });

  it("keeps following a timed-out run whose restart was refused", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING], async () => {
      throw new Error("斷線");
    });
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_LIMIT_MS + POLL_MS);
    expect(store.getSnapshot().timedOut).toBe(true);
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ timedOut: false, problem: { kind: "other" } });
    get.mockResolvedValue(DEBATE_FAILED);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(store.getSnapshot().debate?.status).toBe("failed");
  });
});
