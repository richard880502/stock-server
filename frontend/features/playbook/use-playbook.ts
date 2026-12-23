"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, isAbortError } from "@/lib/api/errors";
import { getPlaybookStock } from "@/lib/api/playbook";

type Failure = { message: string; status: number | null };
export type ResourceState<T> = { key: string | null; data: T | null; error: Failure | null };

/** After a failed load: the data stays only when it answers the same key. */
export function afterFailure<T>(previous: ResourceState<T>, key: string, error: unknown): ResourceState<T> {
  return {
    key,
    data: previous.key === key ? previous.data : null,
    error: {
      message: error instanceof Error ? error.message : "無法取得進出場資料",
      status: error instanceof ApiError ? error.status : null,
    },
  };
}

/** What a caller sees for `key`; `previous` is the last answer of another key while loading. */
export function viewOf<T>(state: ResourceState<T>, key: string) {
  const current = state.key === key;
  const data = current ? state.data : null;
  const error = current ? state.error : null;
  return {
    data,
    error,
    loading: !current || (data === null && error === null),
    previous: current ? null : state.data,
  };
}

/**
 * Loads one playbook answer. `reload` fetches again and keeps the data on screen; a different
 * `key` never shows the previous key's data as its own (`previous` has it until the answer
 * comes). `load` must be stable for a given `key`.
 */
export function usePlaybookResource<T>(key: string, load: (key: string, signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<ResourceState<T>>({ key: null, data: null, error: null });
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    load(key, controller.signal)
      .then((data) => setState({ key, data, error: null }))
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        setState((previous) => afterFailure(previous, key, error));
      });
    return () => controller.abort();
  }, [key, load, attempt]);

  return { ...viewOf(state, key), reload };
}

const loadStock = (symbol: string, signal: AbortSignal) => getPlaybookStock(symbol, { signal });

/** The verdict on one stock; `holding` is filled for a signed-in holder. */
export const usePlaybookStock = (symbol: string) => usePlaybookResource(symbol, loadStock);
