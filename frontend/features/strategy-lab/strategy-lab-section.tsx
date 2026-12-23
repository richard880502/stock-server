"use client";

import { useCallback, useEffect, useRef, useState, type Ref } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Card } from "@/components/card";
import { useScreenerMeta } from "@/features/screener/use-screener-meta";
import { useSession } from "@/lib/api/session";
import { getLabMeta, getRun, listRuns, proposeStrategy, submitRun } from "@/lib/api/strategy-lab";
import type { LabMeta, StrategyRun, StrategyRunList as RunList, StrategyStatus } from "@/lib/api/strategy-lab-types";
import type { ScreenerPreset } from "@/lib/api/types";
import {
  canRunPreset,
  canSubmit,
  chosenPreset,
  EXAMPLE_GOALS,
  finishedWhilePolling,
  goalCounter,
  HISTORY_PAGE,
  historyGroups,
  historyLabel,
  historyLine,
  labErrorMessage,
  labGate,
  type LabGate,
  orderPresets,
  POLL_INTERVAL_MS,
  pollDecision,
  presetSpec,
  QUICK_DEFAULT,
  QUICK_MARKET_FILTER,
  QUICK_TOP_CHOICES,
  type QuickChoice,
  RUN_PARAM,
  runHref,
  shouldRetryPoll,
  WAIT_ESTIMATE,
} from "./lab-logic";
import { isPending } from "./describe";
import { Elapsed, StrategyRunView } from "./strategy-result";
import { StrategyRunList } from "./strategy-run-list";

const CLOSING_NOTE = "研究工具，不構成投資建議。通過檢查只代表過去這段期間的表現，不代表未來。";

const GATE_NOTICE: Partial<Record<LabGate, string>> = {
  guest: "策略實驗室需要以 Google 帳戶登入；使用 API 金鑰或密碼登入時無法使用。請登出後改用 Google 帳戶登入。",
  panel: "歷史資料還在準備中，現在還不能測試策略，請稍後再回來。",
  llm: "尚未設定 AI 模型，目前無法把你的需求寫成條件；仍可直接回測現成組合。",
};

export type StrategyLabViewProps = {
  gate: LabGate;
  meta: LabMeta | null;
  goal: string;
  submitting: boolean;
  /** Text of the red alert line; null when there is none. */
  error: string | null;
  run: StrategyRun | null;
  /** The current run is still pending but polling gave up. */
  timedOut: boolean;
  history: RunList | null;
  selectedId: string | null;
  onGoalChange: (value: string) => void;
  onSubmit: () => void;
  onSelect: (id: string) => void;
  /** The screener's presets; empty while they load. */
  presets: ScreenerPreset[];
  quick: QuickChoice;
  quickSubmitting: boolean;
  quickError: string | null;
  /** When the pending AI proposal was sent (epoch ms). */
  submittingSince?: number;
  /** The result column, scrolled into view after a run is opened. */
  mainRef?: Ref<HTMLDivElement>;
  onQuickChange: (choice: QuickChoice) => void;
  onQuickSubmit: () => void;
};

/** Backtest a screener preset as it is: nothing to type and no model call. */
function QuickRunForm({
  gate,
  meta,
  presets,
  quick,
  quickSubmitting,
  quickError,
  onQuickChange,
  onQuickSubmit,
}: Pick<
  StrategyLabViewProps,
  "gate" | "meta" | "presets" | "quick" | "quickSubmitting" | "quickError" | "onQuickChange" | "onQuickSubmit"
>) {
  const preset = chosenPreset(presets, quick.presetKey);
  const off = !canRunPreset(gate) || preset === null;
  const tops = QUICK_TOP_CHOICES.filter((top) => !meta || (top >= meta.top_min && top <= meta.top_max));
  return (
    <form
      className="lab-form"
      aria-label="直接回測現成組合"
      onSubmit={(event) => {
        event.preventDefault();
        if (!off && !quickSubmitting) onQuickSubmit();
      }}
    >
      <div className="lab-quick-fields">
        <label className="field">
          <span className="field-label">現成組合</span>
          <select
            className="input"
            value={preset?.key ?? ""}
            disabled={off}
            onChange={(event) => onQuickChange({ ...quick, presetKey: event.target.value })}
          >
            {presets.map((item) => (
              <option key={item.key} value={item.key}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span className="field-label">持有天數</span>
          <select
            className="input"
            value={quick.holdSessions}
            disabled={off}
            onChange={(event) => onQuickChange({ ...quick, holdSessions: Number(event.target.value) })}
          >
            {(meta?.hold_choices ?? [quick.holdSessions]).map((hold) => (
              <option key={hold} value={hold}>
                {hold} 個交易日
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span className="field-label">檔數</span>
          <select
            className="input"
            value={quick.topN}
            disabled={off}
            onChange={(event) => onQuickChange({ ...quick, topN: Number(event.target.value) })}
          >
            {tops.map((top) => (
              <option key={top} value={top}>
                {top} 檔
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span className="field-label">大盤規則</span>
          <select
            className="input"
            value={quick.marketRule ? "on" : "off"}
            disabled={off}
            onChange={(event) => onQuickChange({ ...quick, marketRule: event.target.value === "on" })}
          >
            <option value="off">不加，一直持股</option>
            <option value="on">加「大盤進退場」規則</option>
          </select>
        </label>
      </div>
      {preset && <p className="note">{preset.description}</p>}
      {quick.marketRule && (
        <p className="note">
          和市場頁的「大盤進退場」同一套規則：加權指數連 {QUICK_MARKET_FILTER.confirm} 日跌破 {QUICK_MARKET_FILTER.window} 日均線出場、連 {QUICK_MARKET_FILTER.confirm} 日站上進場，出場期間持有現金。回測約每週檢查一次。
        </p>
      )}
      <div className="lab-actions">
        <button type="submit" className="button primary" disabled={off || quickSubmitting}>
          直接回測現成組合
        </button>
        <p className="note">不需要打字，也不使用 AI 次數；回測{WAIT_ESTIMATE}。</p>
      </div>
      {quickError && (
        <p className="lab-error" role="alert">
          {quickError}
        </p>
      )}
    </form>
  );
}

/** Everything the lab shows, decided from props only (the stateful part is StrategyLabSection). */
export function StrategyLabView({
  gate,
  meta,
  goal,
  submitting,
  error,
  run,
  timedOut,
  history,
  selectedId,
  onGoalChange,
  onSubmit,
  onSelect,
  presets,
  quick,
  quickSubmitting,
  quickError,
  submittingSince,
  mainRef,
  onQuickChange,
  onQuickSubmit,
}: StrategyLabViewProps) {
  const maxGoal = meta?.max_goal ?? 200;
  const line = meta ? historyLine(meta) : null;
  const groups = meta ? historyGroups(meta) : null;
  const notice = GATE_NOTICE[gate];
  const formOff = gate !== "ready";
  const submittable = canSubmit(gate, goal, maxGoal, submitting);
  return (
    <div className="lab-section">
      <section className="lab-intro" aria-labelledby="lab-section-title">
        <h2 id="lab-section-title">選股策略實驗室</h2>
        <p>
          用白話寫下你想找什麼樣的股票。AI 只負責把你的需求寫成篩選條件；
          接下來由固定的程式，用已儲存的歷史資料量測這些條件過去的表現。
          通過檢查不代表未來一定獲利，這裡也不會下任何單。
        </p>
        {line && <p className="lab-history-line">{line}</p>}
        {groups && (groups.unusable.length > 0 || groups.short.length > 0) && (
          <details className="lab-history-details">
            <summary>哪些指標的歷史比較短？</summary>
            <p className="note">
              策略只能從它用到的指標全部都有資料的那天開始回測。大部分指標涵蓋全部歷史；下面這些比較短，
              資料會隨時間累積。
            </p>
            {groups.unusable.length > 0 && (
              <p className="lab-history-group">
                <strong>歷史還不夠、暫時不能回測：</strong>
                {groups.unusable.map((metric) => metric.label).join("、")}
              </p>
            )}
            {groups.short.length > 0 && (
              <p className="lab-history-group">
                <strong>可以回測，但期間較短：</strong>
                {groups.short.map(historyLabel).join("、")}
              </p>
            )}
          </details>
        )}
      </section>

      {notice && (
        <p className="notice lab-notice" role="status">
          {notice}
        </p>
      )}

      <QuickRunForm
        gate={gate}
        meta={meta}
        presets={presets}
        quick={quick}
        quickSubmitting={quickSubmitting}
        quickError={quickError}
        onQuickChange={onQuickChange}
        onQuickSubmit={onQuickSubmit}
      />

      <form
        className="lab-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (submittable) onSubmit();
        }}
      >
        <label className="field" htmlFor="lab-goal-input">
          <span className="field-label">你想找什麼樣的股票？</span>
        </label>
        <textarea
          id="lab-goal-input"
          className="input lab-goal-input"
          rows={3}
          maxLength={maxGoal}
          value={goal}
          disabled={formOff}
          placeholder="例如：法人連續買超、營收持續成長的中小型股"
          onChange={(event) => onGoalChange(event.target.value)}
        />
        <p className="lab-goal-count num" aria-live="off">
          {goalCounter(goal, maxGoal)}
        </p>
        <div className="lab-examples" role="group" aria-label="範例需求">
          {EXAMPLE_GOALS.map((example) => (
            <button
              key={example}
              type="button"
              className="lab-example"
              disabled={formOff || submitting}
              onClick={() => onGoalChange(example.slice(0, maxGoal))}
            >
              {example}
            </button>
          ))}
        </div>
        <div className="lab-actions">
          <button type="submit" className="button primary" disabled={!submittable}>
            請 AI 寫成條件並回測
          </button>
          {submitting && (
            <p className="lab-submitting" role="status">
              AI 正在把你的需求寫成條件，接著回測，全部{WAIT_ESTIMATE}
              {submittingSince !== undefined && (
                <>
                  ，<Elapsed since={submittingSince} />
                </>
              )}
              …
            </p>
          )}
        </div>
        {error && (
          <p className="lab-error" role="alert">
            {error}
          </p>
        )}
      </form>

      <div className="lab-layout">
        <div className="lab-main" ref={mainRef}>
          {run ? (
            <>
              <StrategyRunView run={run} />
              {timedOut && (
                <p className="lab-status" role="status">
                  這次回測比平常久，系統仍在計算。你可以先離開，稍後從右側（或下方）的歷史紀錄再開啟這筆結果。
                </p>
              )}
            </>
          ) : (
            <p className="note lab-placeholder">選一個現成組合或送出需求後，條件與回測結果會顯示在這裡。</p>
          )}
        </div>
        <Card className="lab-side" title="測試過的策略" sub={history ? `共 ${history.total} 筆` : undefined}>
          <StrategyRunList items={history?.items ?? []} selectedId={selectedId} onSelect={onSelect} />
        </Card>
      </div>

      <p className="note lab-closing">{CLOSING_NOTE}</p>
    </div>
  );
}

/** 選股策略實驗室: fetches meta and history, submits goals, and polls a pending run. */
export function StrategyLabSection() {
  const { phase, user } = useSession();
  const signedIn = phase === "ready" ? user !== null : null;
  const [meta, setMeta] = useState<LabMeta | null>(null);
  const [goal, setGoal] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [run, setRun] = useState<StrategyRun | null>(null);
  const [timedOut, setTimedOut] = useState(false);
  // Bumped on every submit and every pick from the history, so picking the same run again
  // after the polling gave up (timeout or an error) starts it again.
  const [pollRound, setPollRound] = useState(0);
  const [history, setHistory] = useState<RunList | null>(null);

  // Bumped whenever a different run takes the stage; late answers for an old one are dropped.
  const stage = useRef(0);
  // The run named by the last load or ?run= write, so the URL effect does not load it twice.
  const shown = useRef<string | null>(null);
  // False once the user left the lab: a late answer must not rewrite the URL.
  const mounted = useRef(true);
  const mainRef = useRef<HTMLDivElement>(null);
  const [scrollRound, setScrollRound] = useState(0);

  const router = useRouter();
  const runParam = useSearchParams()?.get(RUN_PARAM) ?? null;
  const { meta: screener, error: screenerError } = useScreenerMeta();
  const presets = orderPresets(screener?.presets ?? []);
  const [quick, setQuick] = useState<QuickChoice>(QUICK_DEFAULT);
  const [quickSubmitting, setQuickSubmitting] = useState(false);
  const [quickError, setQuickError] = useState<string | null>(null);
  const [submittingSince, setSubmittingSince] = useState<number>();

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    // Instant on purpose: a smooth scroll is cancelled by the ?run= URL update.
    if (scrollRound > 0) mainRef.current?.scrollIntoView({ block: "start" });
  }, [scrollRound]);

  const remember = useCallback(
    (id: string) => {
      if (!mounted.current) return;
      shown.current = id;
      const current = new URLSearchParams(window.location.search);
      router.replace(runHref(current, id), { scroll: false });
    },
    [router],
  );

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await listRuns({ limit: HISTORY_PAGE, offset: 0 }));
    } catch {
      // The history is a convenience: keep the last list and stay quiet.
    }
  }, []);

  useEffect(() => {
    if (signedIn !== true) return;
    const controller = new AbortController();
    getLabMeta({ signal: controller.signal })
      .then(setMeta)
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(labErrorMessage(reason));
      });
    listRuns({ limit: HISTORY_PAGE, offset: 0 }, { signal: controller.signal })
      .then(setHistory)
      .catch(() => undefined);
    return () => controller.abort();
  }, [signedIn]);

  const runId = run?.id ?? null;
  const pending = run ? isPending(run.status) : false;
  // Depends on the id and on "pending or not" only: queued -> running must not restart the 5 minutes.
  useEffect(() => {
    if (runId === null || !pending) return;
    const startedAt = Date.now();
    let status: StrategyStatus = "running";
    // The status the history list was last refreshed for: the list must not keep saying
    // "queued" while this run is already being computed.
    let listed: StrategyStatus | null = null;
    let timer: number | undefined;
    let cancelled = false;
    const schedule = () => {
      const decision = pollDecision(status, Date.now() - startedAt);
      if (decision === "stop") return;
      if (decision === "timeout") {
        setTimedOut(true);
        return;
      }
      timer = window.setTimeout(tick, POLL_INTERVAL_MS);
    };
    const tick = async () => {
      try {
        const next = await getRun(runId);
        if (cancelled) return;
        const finished = finishedWhilePolling(status, next.status);
        status = next.status;
        setRun(next);
        if (finished || next.status !== listed) {
          listed = next.status;
          void refreshHistory();
        }
      } catch (reason) {
        if (cancelled) return;
        if (!shouldRetryPoll(reason)) {
          setError(labErrorMessage(reason));
          return;
        }
      }
      schedule();
    };
    schedule();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [runId, pending, pollRound, refreshHistory]);

  /** A newly created (or found again) run takes the stage. */
  const present = useCallback(
    (created: StrategyRun) => {
      stage.current += 1;
      setTimedOut(false);
      setPollRound((round) => round + 1);
      setRun(created);
      setScrollRound((round) => round + 1);
      remember(created.id);
      void refreshHistory();
    },
    [refreshHistory, remember],
  );

  const submit = useCallback(async () => {
    setSubmitting(true);
    setSubmittingSince(Date.now());
    setError(null);
    try {
      present(await proposeStrategy(goal.trim()));
    } catch (reason) {
      // The typed goal stays: only the message changes.
      setError(labErrorMessage(reason));
    } finally {
      setSubmitting(false);
    }
  }, [goal, present]);

  const preset = chosenPreset(presets, quick.presetKey);
  const submitQuick = async () => {
    if (!preset) return;
    setQuickSubmitting(true);
    setQuickError(null);
    try {
      present(await submitRun(presetSpec(preset, quick)));
    } catch (reason) {
      setQuickError(labErrorMessage(reason));
    } finally {
      setQuickSubmitting(false);
    }
  };

  const load = useCallback(async (id: string, scroll: boolean) => {
    stage.current += 1;
    const mine = stage.current;
    shown.current = id;
    setError(null);
    setTimedOut(false);
    try {
      const picked = await getRun(id);
      if (stage.current === mine) {
        setRun(picked);
        setPollRound((round) => round + 1);
        if (scroll) setScrollRound((round) => round + 1);
      }
    } catch (reason) {
      if (stage.current === mine) setError(labErrorMessage(reason));
    }
  }, []);

  // Coming back to the page (or following a link) with ?run= opens that run again.
  useEffect(() => {
    if (signedIn === true && runParam && runParam !== shown.current) void load(runParam, false);
  }, [signedIn, runParam, load]);

  const select = (id: string) => {
    remember(id);
    void load(id, true);
  };

  return (
    <StrategyLabView
      gate={labGate(signedIn, meta)}
      meta={meta}
      goal={goal}
      submitting={submitting}
      error={error}
      run={run}
      timedOut={timedOut}
      history={history}
      selectedId={run?.id ?? null}
      onGoalChange={setGoal}
      onSubmit={() => void submit()}
      onSelect={select}
      presets={presets}
      quick={quick}
      quickSubmitting={quickSubmitting}
      quickError={quickError ?? screenerError}
      submittingSince={submittingSince}
      mainRef={mainRef}
      onQuickChange={setQuick}
      onQuickSubmit={() => void submitQuick()}
    />
  );
}
