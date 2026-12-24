import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, RateLimitError } from "@/lib/api/errors";
import type { PlaybookDebate } from "@/lib/api/playbook";
import { DEBATE_DONE, DEBATE_FAILED, DEBATE_OUTDATED, DEBATE_RUNNING } from "./fixtures";
import { CLOSED_DETAIL, createDebateStore, POLL_LIMIT_MS, POLL_MS, problemOf, SLOW_MS } from "./use-debate";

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
  it("reads every 1.5 seconds until done, then stops", async () => {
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

  it("gives up after about four minutes, and can look again", async () => {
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

describe("a slow run", () => {
  it("is told apart after 45 seconds, and forgotten when it ends", async () => {
    const running = { ...DEBATE_RUNNING, started_at: new Date().toISOString() };
    const { store, get } = storeFor([running]);
    await store.connect();
    await vi.advanceTimersByTimeAsync(SLOW_MS - POLL_MS);
    expect(store.getSnapshot().slow).toBe(false);
    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(store.getSnapshot().slow).toBe(true);
    get.mockResolvedValue({ ...DEBATE_DONE, started_at: running.started_at });
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(store.getSnapshot()).toMatchObject({ slow: false, debate: { status: "done" } });
  });
});

describe("a lost reply to a start", () => {
  const lose = async (): Promise<never> => {
    throw new Error("Failed to fetch");
  };

  it("follows the run it finds, with one read and no second start", async () => {
    const { store, get, post } = storeFor([null, DEBATE_RUNNING, DEBATE_DONE], lose);
    await store.connect();
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ problem: null, sending: false, debate: { status: "running" } });
    expect(get).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(store.getSnapshot().debate?.status).toBe("done");
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("also asks after a proxy's 502, and takes a debate that already finished", async () => {
    const { store } = storeFor([null, DEBATE_DONE], async () => {
      throw new ApiError("服務回應異常（HTTP 502）", 502);
    });
    await store.connect();
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ problem: null, debate: { status: "done" } });
  });

  it("says it is checking until the read answers", async () => {
    const { store, get } = storeFor([null], lose);
    await store.connect();
    let answer: (debate: null) => void = () => {};
    get.mockReturnValueOnce(new Promise<null>((resolve) => (answer = resolve)));
    const started = store.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(store.getSnapshot().problem?.kind).toBe("checking");
    answer(null);
    await started;
    expect(store.getSnapshot().problem).toEqual({ kind: "other", message: "Failed to fetch" });
  });

  it.each([
    ["the failed run from before is all there is", [DEBATE_FAILED]],
    ["the outdated debate from before is all there is", [DEBATE_OUTDATED]],
  ])("keeps the reason when %s", async (_name, answers) => {
    const { store } = storeFor(answers as (PlaybookDebate | Error)[], lose);
    await store.connect();
    const before = store.getSnapshot().debate;
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ problem: { kind: "other" }, debate: before });
  });

  it("does not claim that nothing was sent when the read fails too", async () => {
    const { store, post } = storeFor([DEBATE_FAILED, new Error("斷線"), DEBATE_RUNNING], lose);
    await store.connect();
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ problem: { kind: "unknown" }, debate: DEBATE_FAILED });
    await store.refresh();
    expect(store.getSnapshot()).toMatchObject({ problem: null, debate: { status: "running" } });
    expect(post).toHaveBeenCalledTimes(1);
    store.disconnect();
  });

  it("forgets its doubt once polling an earlier run answers", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING], lose);
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_LIMIT_MS + POLL_MS);
    get.mockRejectedValueOnce(new Error("斷線"));
    await store.start();
    expect(store.getSnapshot().problem?.kind).toBe("unknown");
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(store.getSnapshot()).toMatchObject({ problem: null, debate: { status: "running" } });
    store.disconnect();
  });

  it.each([new RateLimitError("額滿"), new ApiError("不齊", 409)])("does not ask after a clear refusal: %s", async (error) => {
    const { store, get } = storeFor([null], async () => {
      throw error;
    });
    await store.connect();
    await store.start();
    expect(get).toHaveBeenCalledTimes(1);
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

  it("keeps following a timed-out run whose restart got no answer", async () => {
    const { store, get } = storeFor([DEBATE_RUNNING], async () => {
      throw new Error("斷線");
    });
    await store.connect();
    await vi.advanceTimersByTimeAsync(POLL_LIMIT_MS + POLL_MS);
    expect(store.getSnapshot().timedOut).toBe(true);
    await store.start();
    expect(store.getSnapshot()).toMatchObject({ timedOut: false, problem: null, debate: { status: "running" } });
    get.mockResolvedValue(DEBATE_FAILED);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(store.getSnapshot().debate?.status).toBe("failed");
  });
});
