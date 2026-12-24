"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { ApiError, RateLimitError } from "@/lib/api/errors";
import { getPlaybookDebate, type PlaybookDebate, startPlaybookDebate } from "@/lib/api/playbook";

export const POLL_MS = 3_000;
export const POLL_LIMIT_MS = 10 * 60_000;
export const CLOSED_DETAIL = "辯論功能尚未開放";

/** Why a request could not be served; each kind has its own text on screen. */
export type DebateProblem = {
  kind: "closed" | "quota" | "llm" | "unavailable" | "other";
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
      return;
    }
    pollSince ??= Date.now();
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
      set({ open: true, loaded: true, debate, loadError: null });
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
      set({ sending: true, problem: null, loadError: null, timedOut: false });
      try {
        const debate = await calls.start(symbol);
        if (mine !== epoch) return;
        set({ sending: false, loaded: true, debate });
        follow(debate);
      } catch (error) {
        if (mine !== epoch) return;
        set({ sending: false, problem: problemOf(error) });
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

/** The debate on one stock, shared by the rail and the watchlist drawer. */
export function useDebate(symbol: string): DebateControl {
  const store = useMemo(
    () => createDebateStore(symbol, api, { knownOpen: endpointOpen, onOpen: rememberOpen }),
    [symbol],
  );
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
  useEffect(() => {
    void store.connect();
    return store.disconnect;
  }, [store]);
  return { ...state, start: () => void store.start(), refresh: () => void store.refresh() };
}
