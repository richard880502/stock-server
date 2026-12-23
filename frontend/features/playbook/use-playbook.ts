"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, isAbortError } from "@/lib/api/errors";
import { getPlaybookStock } from "@/lib/api/playbook";

type Failure = { message: string; status: number | null };
type State<T> = { key: string | null; data: T | null; error: Failure | null };

/**
 * Loads one playbook answer. `reload` fetches again and keeps the data on screen; a different
 * `key` never shows the previous key's data. `load` must be stable for a given `key`.
 */
export function usePlaybookResource<T>(key: string, load: (key: string, signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<State<T>>({ key: null, data: null, error: null });
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    load(key, controller.signal)
      .then((data) => setState({ key, data, error: null }))
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        const failure = {
          message: error instanceof Error ? error.message : "無法取得進出場資料",
          status: error instanceof ApiError ? error.status : null,
        };
        setState((previous) => ({ key, data: previous.key === key ? previous.data : null, error: failure }));
      });
    return () => controller.abort();
  }, [key, load, attempt]);

  const current = state.key === key;
  const data = current ? state.data : null;
  const error = current ? state.error : null;
  return { data, error, loading: !current || (data === null && error === null), reload };
}

const loadStock = (symbol: string, signal: AbortSignal) => getPlaybookStock(symbol, { signal });

/** The verdict on one stock; `holding` is filled for a signed-in holder. */
export const usePlaybookStock = (symbol: string) => usePlaybookResource(symbol, loadStock);
