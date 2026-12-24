"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { ApiError, RateLimitError } from "@/lib/api/errors";
import { getPlaybookDebate, type PlaybookDebate, startPlaybookDebate } from "@/lib/api/playbook";

export const POLL_MS = 1_500;
/** The server ends a run after 240 s. */
export const POLL_LIMIT_MS = 250_000;
/** Runs take about 20 s; from here on the panel says that this one is slower. */
export const SLOW_MS = 45_000;
export const CLOSED_DETAIL = "辯論功能尚未開放";

/** Why a request could not be served; each kind has its own text on screen. */
export type DebateProblem = {
  /**
   * "checking": the start got no usable answer, and one read is finding out whether it runs.
   * "unknown": that read failed too.
   */
  kind: "closed" | "quota" | "llm" | "unavailable" | "checking" | "unknown" | "other";
  message: string;
};

export type DebateState = {
  /**
   * The endpoint has answered (a debate or "none yet"). Until then, and while the feature is
   * switched off, callers keep showing the old debate.
   */
  open: boolean;
  /** `debate` answers the latest GET or POST (null: none yet). */
  loaded: boolean;
  debate: PlaybookDebate | null;
  sending: boolean;
  problem: DebateProblem | null;
  loadError: string | null;
  /** Polling gave up on a run that did not finish in time. */
  timedOut: boolean;
  /** The run is taking clearly longer than usual. */
  slow: boolean;
};

export type DebateApi = {
  get: (symbol: string, signal: AbortSignal) => Promise<PlaybookDebate | null>;
  start: (symbol: string) => Promise<PlaybookDebate>;
};

const api: DebateApi = {
  get: (symbol, signal) => getPlaybookDebate(symbol, { signal }),
  start: (symbol) => startPlaybookDebate(symbol),
};

export const initialDebateState = (open: boolean): DebateState => ({
  open,
  loaded: false,
  debate: null,
  sending: false,
  problem: null,
  loadError: null,
  timedOut: false,
  slow: false,
});

const isClosed = (error: unknown) =>
  error instanceof ApiError && error.status === 503 && error.message === CLOSED_DETAIL;

export function problemOf(error: unknown): DebateProblem {
  const message = error instanceof Error ? error.message : "請稍後再試。";
  if (isClosed(error)) return { kind: "closed", message };
  if (error instanceof RateLimitError) return { kind: "quota", message };
  if (error instanceof ApiError) {
    if (error.status === 409) return { kind: "unavailable", message };
    if (error.status === 503 && message.startsWith("LLM is not configured")) return { kind: "llm", message };
  }
  return { kind: "other", message };
}

/**
 * Whether `next` answers a start: a run in progress (restarting one that is still going gives the
 * same run back), or a finished one that was not there before.
 */
const startedSince = (next: PlaybookDebate | null, before: PlaybookDebate | null): boolean =>
  next !== null &&
  (next.status === "running" ||
    ((next.id !== before?.id || next.started_at !== before.started_at) && !next.outdated));

/** One stock's debate: a GET on connect, a POST only on `start`, polling while it runs. */
export function createDebateStore(
  symbol: string,
  calls: DebateApi = api,
  { knownOpen = false, onOpen = () => {} }: { knownOpen?: boolean; onOpen?: (open: boolean) => void } = {},
) {
  let state = initialDebateState(knownOpen);
  const listeners = new Set<() => void>();
  // Bumped whenever earlier answers must be ignored.
  let epoch = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let request: AbortController | null = null;
  let pollSince: number | null = null;

  const set = (patch: Partial<DebateState>) => {
    state = { ...state, ...patch };
    listeners.forEach((listener) => listener());
  };

  const halt = () => {
    epoch += 1;
    clearTimeout(timer);
    request?.abort();
  };

  const follow = (debate: PlaybookDebate | null) => {
    if (debate?.status !== "running") {
      pollSince = null;
      set({ slow: false });
      return;
    }
    pollSince ??= Date.now();
    set({ slow: Date.now() - Date.parse(debate.started_at) >= SLOW_MS });
    if (Date.now() - pollSince >= POLL_LIMIT_MS) {
      set({ timedOut: true });
      return;
    }
    timer = setTimeout(() => void read(), POLL_MS);
  };

  const read = async () => {
    const mine = epoch;
    request = new AbortController();
    try {
      const debate = await calls.get(symbol, request.signal);
      if (mine !== epoch) return;
      onOpen(true);
      set({
        open: true,
        loaded: true,
        debate,
        loadError: null,
        problem: state.problem?.kind === "unknown" ? null : state.problem,
      });
      follow(debate);
    } catch (error) {
      if (mine !== epoch) return;
      if (isClosed(error)) {
        onOpen(false);
        // A panel already on screen says so; otherwise the old debate simply stays.
        set(state.loaded ? { problem: problemOf(error), debate: null } : { open: false });
        return;
      }
      set({ loadError: error instanceof Error ? error.message : "無法取得辯論結果" });
      // A failed poll is tried again; the run goes on in the background.
      follow(state.debate);
    }
  };

  const refresh = () => {
    halt();
    pollSince = null;
    set({ timedOut: false, loadError: null, problem: null });
    return read();
  };

  return {
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    getSnapshot: () => state,
    connect: () => {
      set({ sending: false });
      return refresh();
    },
    disconnect: halt,
    refresh,
    start: async () => {
      if (state.sending) return;
      halt();
      pollSince = null;
      const mine = epoch;
      set({ sending: true, problem: null, loadError: null, timedOut: false, slow: false });
      try {
        const debate = await calls.start(symbol);
        if (mine !== epoch) return;
        set({ sending: false, loaded: true, debate });
        follow(debate);
      } catch (error) {
        if (mine !== epoch) return;
        const problem = problemOf(error);
        const lost = problem.kind === "other";
        set({ sending: false, problem: lost ? { ...problem, kind: "checking" } : problem });
        if (lost) {
          // The server charges and starts the run before it answers, so a lost reply (or a
          // proxy's 502) can hide a run that was paid for. One read tells; never a second POST.
          const before = state.debate;
          request = new AbortController();
          let found: PlaybookDebate | null = null;
          let answered = true;
          try {
            found = await calls.get(symbol, request.signal);
          } catch {
            answered = false;
          }
          if (mine !== epoch) return;
          // Only an answer can tell that nothing started.
          const unsettled: DebateProblem = answered ? problem : { ...problem, kind: "unknown" };
          set({
            debate: found ?? before,
            loaded: state.loaded || found !== null,
            problem: startedSince(found, before) ? null : unsettled,
          });
        }
        // Restarting a timed-out run stopped its polling; without this it would look stuck.
        follow(state.debate);
      }
    },
  };
}

// Remembered across stocks so that switching symbols does not flash the old debate button.
let endpointOpen = false;
const rememberOpen = (open: boolean) => {
  endpointOpen = open;
};

export type DebateControl = DebateState & { start: () => void; refresh: () => void };

/**
 * The debate on one stock, shared by the stock page, the rail and the watchlist drawer. Use one
 * per stock and page and pass it on; a null symbol (someone else already has it) asks nothing.
 */
export function useDebate(symbol: string | null): DebateControl {
  const store = useMemo(
    () => createDebateStore(symbol ?? "", api, { knownOpen: endpointOpen, onOpen: rememberOpen }),
    [symbol],
  );
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
  useEffect(() => {
    if (symbol === null) return;
    void store.connect();
    return store.disconnect;
  }, [store, symbol]);
  return { ...state, start: () => void store.start(), refresh: () => void store.refresh() };
}
