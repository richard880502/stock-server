import { describe, expect, it } from "vitest";

import { ApiError, RateLimitError } from "@/lib/api/errors";
import type { LabMeta, LabMetric } from "@/lib/api/strategy-lab-types";
import type { ScreenerPreset } from "@/lib/api/types";
import {
  canRunPreset,
  canSubmit,
  chosenPreset,
  elapsedText,
  orderPresets,
  presetSpec,
  runHref,
  finishedWhilePolling,
  goalCounter,
  historyGroups,
  historyLabel,
  historyLine,
  labErrorMessage,
  labGate,
  parseView,
  POLL_LIMIT_MS,
  pollDecision,
  shouldRetryPoll,
  viewHref,
} from "./lab-logic";

const META: LabMeta = {
  llm_enabled: true,
  panel: { available: true, version: "v1", as_of: "2026-12-04", first_day: "2020-01-02", sample_dates: 312 },
  metrics: [],
  hold_choices: [20, 60],
  min_history_dates: {},
  top_min: 5,
  top_max: 50,
  max_filters: 8,
  max_goal: 200,
  notes: [],
};

/** A small meta with the history fields filled in, so the grouping rules can be tested. */
function metaWith(metrics: LabMetric[], sampleDates = 67): LabMeta {
  return {
    llm_enabled: true,
    panel: { available: true, version: "v", as_of: "2026-12-04", first_day: "2025-07-28", sample_dates: sampleDates },
    metrics,
    hold_choices: [5, 20, 60],
    min_history_dates: { "5": 7, "20": 22, "60": 62 },
    top_min: 5,
    top_max: 50,
    max_filters: 8,
    max_goal: 200,
    notes: [],
  };
}

function metric(key: string, historyDates: number | null, historyFrom: string | null = null): LabMetric {
  return {
    key,
    label: key,
    group: "估值",
    unit: "倍",
    kind: "number",
    description: "",
    history_from: historyFrom,
    history_dates: historyDates,
  };
}

describe("parseView / viewHref", () => {
  it("?view=lab opens the lab, everything else the single-stock page", () => {
    expect(parseView("lab")).toBe("lab");
    expect(parseView(null)).toBe("single");
    expect(parseView(undefined)).toBe("single");
    expect(parseView("")).toBe("single");
    expect(parseView("other")).toBe("single");
  });

  it("builds links that keep other parameters", () => {
    expect(viewHref("lab", null)).toBe("/backtest?view=lab");
    expect(viewHref("single", null)).toBe("/backtest");
    expect(viewHref("lab", new URLSearchParams("symbol=2330.TW"))).toBe("/backtest?symbol=2330.TW&view=lab");
    expect(viewHref("single", new URLSearchParams("symbol=2330.TW&view=lab"))).toBe("/backtest?symbol=2330.TW");
  });
});

describe("labGate / canSubmit", () => {
  it("orders the reasons the form is off", () => {
    expect(labGate(false, META)).toBe("guest");
    expect(labGate(true, null)).toBe("loading");
    expect(labGate(null, null)).toBe("loading");
    expect(labGate(true, { ...META, panel: { ...META.panel, available: false } })).toBe("panel");
    expect(labGate(true, { ...META, llm_enabled: false })).toBe("llm");
    expect(labGate(true, META)).toBe("ready");
  });

  it("needs text, a ready gate, no request in flight and no overflow", () => {
    expect(canSubmit("ready", "低本益比", 200, false)).toBe(true);
    expect(canSubmit("ready", "   ", 200, false)).toBe(false);
    expect(canSubmit("ready", "低本益比", 200, true)).toBe(false);
    expect(canSubmit("llm", "低本益比", 200, false)).toBe(false);
    expect(canSubmit("ready", "x".repeat(201), 200, false)).toBe(false);
    expect(goalCounter("低本益比", 200)).toBe("4/200");
  });

  it("writes the stored-history line only when history exists", () => {
    expect(historyLine(META)).toBe("歷史到 2026-12-04，共 312 個取樣日");
    expect(historyLine({ ...META, panel: { ...META.panel, available: false } })).toBeNull();
  });
});

describe("historyGroups", () => {
  it("is null when the stored history is not available", () => {
    const meta = metaWith([metric("pe", 51)]);
    expect(historyGroups({ ...meta, panel: { ...meta.panel, available: false } })).toBeNull();
  });

  it("is null when no metric records its history", () => {
    expect(historyGroups(metaWith([metric("pe", null), metric("pb", null)]))).toBeNull();
  });

  it("splits metrics by how far back they go", () => {
    const groups = historyGroups(
      metaWith([metric("a", 0), metric("b", 2), metric("c", 51, "2025-11-21"), metric("d", 67)]),
    );
    expect(groups?.unusable.map((item) => item.key)).toEqual(["a", "b"]);
    expect(groups?.short.map((item) => item.key)).toEqual(["c"]);
  });

  it("sorts short metrics by history_dates ascending, ties keep the catalogue order", () => {
    const groups = historyGroups(
      metaWith([metric("a", 51), metric("b", 22), metric("c", 22), metric("d", 67)]),
    );
    expect(groups?.short.map((item) => item.key)).toEqual(["b", "c", "a"]);
  });

  it("skips metrics without a recorded history while grouping the others", () => {
    const groups = historyGroups(metaWith([metric("a", null), metric("b", 3), metric("c", 67)]));
    expect(groups?.unusable.map((item) => item.key)).toEqual(["b"]);
    expect(groups?.short).toEqual([]);
  });
});

describe("historyLabel", () => {
  it("names the first sample date when it is known", () => {
    expect(historyLabel(metric("pe", 51, "2025-11-21"))).toBe("pe（51 個取樣日，2025-11-21 起）");
  });

  it("falls back to the date count alone", () => {
    expect(historyLabel(metric("pe", 51))).toBe("pe（51 個取樣日）");
    expect(historyLabel(metric("pe", null))).toBe("pe（0 個取樣日）");
  });
});

describe("polling", () => {
  it("polls pending runs, stops finished ones, times out after five minutes", () => {
    expect(pollDecision("queued", 0)).toBe("poll");
    expect(pollDecision("running", POLL_LIMIT_MS - 1)).toBe("poll");
    expect(pollDecision("running", POLL_LIMIT_MS)).toBe("timeout");
    expect(pollDecision("done", 0)).toBe("stop");
    expect(pollDecision("failed", 0)).toBe("stop");
    expect(pollDecision("rejected", 0)).toBe("stop");
  });

  it("retries network and 5xx failures but not 4xx", () => {
    expect(shouldRetryPoll(new TypeError("Failed to fetch"))).toBe(true);
    expect(shouldRetryPoll(new ApiError("x", 502))).toBe(true);
    expect(shouldRetryPoll(new ApiError("x", 404))).toBe(false);
    expect(shouldRetryPoll(new RateLimitError("x"))).toBe(false);
  });

  it("refreshes the history only when a pending run ends", () => {
    expect(finishedWhilePolling("running", "done")).toBe(true);
    expect(finishedWhilePolling("queued", "failed")).toBe(true);
    expect(finishedWhilePolling("queued", "running")).toBe(false);
    expect(finishedWhilePolling("done", "done")).toBe(false);
  });
});

describe("labErrorMessage", () => {
  it("shows the server's own message", () => {
    expect(labErrorMessage(new ApiError("今天的 AI 次數用完了", 429))).toBe("今天的 AI 次數用完了");
    expect(labErrorMessage(new RateLimitError("今日使用次數已達上限"))).toBe("今日使用次數已達上限");
    expect(labErrorMessage(new ApiError("歷史資料尚未準備好", 409))).toBe("歷史資料尚未準備好");
  });

  it("falls back to plain wording per status when the server sent none", () => {
    for (const status of [403, 409, 422, 429, 503]) {
      const text = labErrorMessage(new ApiError(`服務回應異常（HTTP ${status}）`, status));
      expect(text).not.toContain("HTTP");
      expect(text.length).toBeGreaterThan(8);
    }
    expect(labErrorMessage(new ApiError("服務回應異常（HTTP 500）", 500))).toBe("策略實驗室暫時無法使用，請稍後再試。");
  });

  it("explains network failures and unknown errors in Chinese", () => {
    expect(labErrorMessage(new TypeError("Failed to fetch"))).toContain("無法連線");
    expect(labErrorMessage("boom")).toBe("發生未預期的錯誤，請稍後再試。");
  });
});

describe("ready-made combinations", () => {
  const preset = (key: string, filters: ScreenerPreset["filters"] = [], tier?: ScreenerPreset["tier"]): ScreenerPreset => ({
    key,
    tier,
    label: key,
    description: "",
    sort: "surprise",
    order: "desc",
    filters,
    columns: [],
  });

  it("offers the recommended presets first and keeps the rest in order", () => {
    const list = [
      preset("balanced"),
      preset("chip_transfer", [], "data"),
      preset("revenue_surprise", [], "recommended"),
      preset("chip_momentum", [], "recommended"),
      preset("stable", [], "other"),
    ];
    expect(orderPresets(list).map((item) => item.key)).toEqual([
      "revenue_surprise",
      "chip_momentum",
      "balanced",
      "stable",
      "chip_transfer",
    ]);
    expect(chosenPreset(orderPresets(list), "gone")?.key).toBe("revenue_surprise");
    expect(chosenPreset([], "stable")).toBeNull();
  });

  it("turns a preset into the rules as they are", () => {
    const spec = presetSpec(
      preset("p", [
        { key: "avg_turnover_20d", min: 5e7, max: null },
        { key: "trend_aligned", equals: true },
      ]),
      { presetKey: "p", holdSessions: 60, topN: 10, marketRule: false },
    );
    expect(spec).toEqual({
      name: "p・60日・10檔",
      filters: [
        { key: "avg_turnover_20d", min: 5e7 },
        { key: "trend_aligned", equals: true },
      ],
      sort: "surprise",
      order: "desc",
      top_n: 10,
      hold_sessions: 60,
    });
  });

  it("adds the market filter only when asked", () => {
    const spec = presetSpec(preset("p"), { presetKey: "p", holdSessions: 20, topN: 20, marketRule: true });
    expect(spec.market_filter).toEqual({ kind: "index_above_ma", window: 60, confirm: 3 });
  });

  it("needs the history but not the AI model", () => {
    expect(canRunPreset("llm")).toBe(true);
    expect(canRunPreset("ready")).toBe(true);
    expect(canRunPreset("panel")).toBe(false);
    expect(canRunPreset("guest")).toBe(false);
  });

  it("keeps the other query parameters when naming the run", () => {
    expect(runHref(new URLSearchParams("symbol=2330.TW&run=old"), "new")).toBe(
      "/backtest?symbol=2330.TW&run=new&view=lab",
    );
  });

  it("says how long the wait has been", () => {
    expect(elapsedText(-5)).toBe("已等 0 秒");
    expect(elapsedText(45_900)).toBe("已等 45 秒");
    expect(elapsedText(125_000)).toBe("已等 2 分 5 秒");
  });
});
