"use client";

import { useEffect, useState } from "react";
import { getScreenerStudy } from "@/lib/api/endpoints";
import type { ScreenerStudyResponse } from "@/lib/api/types";

// The study is a slow batch job that only changes with a backend deploy: fetch it once per page load.
let cached: ScreenerStudyResponse | null = null;

export function useScreenerStudy() {
  const [study, setStudy] = useState<ScreenerStudyResponse | null>(cached);

  useEffect(() => {
    if (cached) return;
    const controller = new AbortController();
    getScreenerStudy({ signal: controller.signal })
      .then((data) => {
        cached = data;
        setStudy(data);
      })
      .catch(() => {
        // Silent by design: the study is supplementary, so a failure just leaves the panel empty.
      });
    return () => controller.abort();
  }, []);

  return { study };
}
