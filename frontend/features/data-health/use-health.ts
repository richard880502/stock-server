"use client";

import { useCallback, useEffect, useState } from "react";
import { getDataHealth, type HealthReport } from "@/lib/api/data-health";
import { isAbortError } from "@/lib/api/errors";

/** Loads the data-health report once; `retry()` reloads it after an error. */
export function useHealthReport(days: number) {
  const [state, setState] = useState<{ data: HealthReport | null; error: string | null }>({
    data: null,
    error: null,
  });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    getDataHealth(days, { signal: controller.signal })
      .then((data) => setState({ data, error: null }))
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        const message = error instanceof Error ? error.message : "無法取得資料健康狀態";
        setState((previous) => ({ data: previous.data, error: message }));
      });
    return () => controller.abort();
  }, [days, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { ...state, loading: state.data === null && state.error === null, retry };
}
