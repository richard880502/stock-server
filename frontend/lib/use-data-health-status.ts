"use client";

import { useEffect, useState } from "react";
import { getDataHealthStatus, type HealthStatus } from "@/lib/api/data-health";
import { useSession } from "@/lib/api/session";

/** How often the header asks again; the server keeps its answer for a minute anyway. */
const POLL_MS = 5 * 60 * 1000;

/**
 * The overall data-health verdict for the app header. A failed request (signed out, server
 * down) leaves it null, which shows nothing: the header never reports its own trouble.
 */
export function useDataHealthStatus(): HealthStatus | null {
  const [status, setStatus] = useState<HealthStatus | null>(null);
  // Primitives only: the effect re-runs when the session finishes loading or the signed-in
  // user changes (so the alert does not wait for the next poll after signing in), never on
  // unrelated session updates, and a failed request cannot trigger another one.
  const { phase, user } = useSession();
  const userId = user?.id ?? null;
  useEffect(() => {
    if (phase !== "ready") return;
    let cancelled = false;
    const controller = new AbortController();
    const load = () => {
      getDataHealthStatus({ signal: controller.signal })
        .then((next) => {
          if (!cancelled) setStatus(next);
        })
        .catch(() => {
          if (!cancelled) setStatus(null);
        });
    };
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => {
      cancelled = true;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [phase, userId]);
  return status;
}
