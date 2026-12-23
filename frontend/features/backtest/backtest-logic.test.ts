import { describe, expect, it } from "vitest";

import type { BacktestJob } from "@/lib/api/types";
import { ALL_HISTORY_START, coverageNotice, periodStart, pollBacktest } from "./backtest-logic";

const job = (status: string) => ({ id: "job-1", status }) as BacktestJob;

/** A fake clock and a job that completes `seconds` after it was created. */
function slowJob(seconds: number) {
  let now = 0;
  return {
    read: async () => job(now >= seconds * 1_000 ? "completed" : "running"),
    wait: async (ms: number) => {
      now += ms;
    },
    onJob: () => {},
  };
}

describe("periodStart", () => {
  it("counts back from the data cut-off date", () => {
    expect(periodStart("1y", "", "2026-12-24")).toBe("2025-12-24");
    expect(periodStart("3y", "", "2028-02-29")).toBe("2025-02-28");
    expect(periodStart("custom", "2024-05-01", "2026-12-24")).toBe("2024-05-01");
  });

  it("covers 2022 for 全部", () => {
    expect(periodStart("all", "", "2026-12-24")).toBe(ALL_HISTORY_START);
    expect(ALL_HISTORY_START < "2022-01-01").toBe(true);
  });
});

describe("coverageNotice", () => {
  it("says when a stock's bars start well after the chosen period", () => {
    expect(coverageNotice("2023-12-23", "2025-11-03")).toContain("實際只從 2025-11-03 開始算");
    expect(coverageNotice("2023-12-23", "2023-12-27")).toBeNull();
  });
  it("says when 全部 misses the 2022 bear market", () => {
    expect(coverageNotice(ALL_HISTORY_START, "2025-11-03")).toContain("沒有完整涵蓋 2022 年的空頭");
    expect(coverageNotice(ALL_HISTORY_START, "2019-04-01")).toBeNull();
  });
  it("stays quiet without a result", () => {
    expect(coverageNotice(ALL_HISTORY_START, undefined)).toBeNull();
    expect(coverageNotice(undefined, "2025-11-03")).toBeNull();
  });
});

describe("pollBacktest", () => {
  it("gets the result of a job that runs for 90 seconds", async () => {
    expect((await pollBacktest(slowJob(90))).status).toBe("completed");
  });

  it("hands back an unfinished job, which can be asked for again", async () => {
    const source = slowJob(200);
    expect((await pollBacktest(source)).status).toBe("running");
    expect((await pollBacktest(source)).status).toBe("completed");
  });

  it("rides out a dropped request but not a run of them", async () => {
    let calls = 0;
    const flaky = async () => {
      calls += 1;
      if (calls === 1) throw new Error("offline");
      return job("completed");
    };
    const wait = async () => {};
    expect((await pollBacktest({ read: flaky, wait, onJob: () => {} })).status).toBe("completed");
    const dead = async () => {
      throw new Error("offline");
    };
    await expect(pollBacktest({ read: dead, wait, onJob: () => {} })).rejects.toThrow("offline");
  });
});
