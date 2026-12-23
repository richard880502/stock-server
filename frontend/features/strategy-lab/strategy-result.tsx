import { useEffect, useState } from "react";
import Link from "next/link";
import { WatchlistStar } from "@/components/watchlist-star";
import type {
  MarketPhase,
  StrategyPick,
  StrategyResult,
  StrategyRun,
  StrategySpec,
  StrategyVerdict,
} from "@/lib/api/strategy-lab-types";
import { PresetCurve } from "@/features/screener/preset-curve";
import {
  describeDefence,
  describeFilter,
  describeIndustries,
  describeMarketFilter,
  describeOffsets,
  describeRanking,
  describeTiming,
  describeUniverse,
  formatShare,
  formatSignedPct,
  isPending,
  LEVEL_TEXT,
  levelTone,
  STATUS_TEXT,
  inSampleNote,
  isOldMarketRule,
  OLD_RULE_NOTE,
} from "./describe";
import { elapsedText, WAIT_ESTIMATE } from "./lab-logic";

/** Red for a positive number, green for a negative one (Taiwan convention). */
function toneOf(value: number): string {
  return value > 0 ? "tone-up" : value < 0 ? "tone-down" : "tone-flat";
}

/** "1101.TW" -> "1101"; the exchange suffix is noise for a reader. */
function shortCode(symbol: string): string {
  return symbol.replace(/\.(TW|TWO)$/, "");
}

/** The rules in words, so the reader can check them before looking at any number. */
export function StrategyRules({ spec, oldTiming = false }: { spec: StrategySpec; oldTiming?: boolean }) {
  const industries = describeIndustries(spec.industries);
  return (
    <section className="lab-rules" aria-label="策略條件">
      <h3 className="lab-subheading">{spec.name}</h3>
      <ul className="lab-rule-list">
        <li>{describeUniverse(spec.universe)}</li>
        {industries && <li>{industries}</li>}
        {spec.filters.length === 0 && <li>沒有篩選條件</li>}
        {spec.filters.map((filter) => (
          <li key={filter.key}>{describeFilter(filter)}</li>
        ))}
        <li>{describeRanking(spec)}</li>
        <li>{describeMarketFilter(spec.market_filter, oldTiming)}</li>
        {spec.market_filter?.otherwise && <li>{describeDefence(spec.market_filter.otherwise)}</li>}
      </ul>
      {spec.rationale && <p className="lab-rationale">AI 的說明：{spec.rationale}</p>}
      <p className="note">風險股（處置股）一律排除；排序值缺資料的股票不列入。</p>
    </section>
  );
}

/** What went wrong when the proposal was rejected, and how many times it was retried. */
export function StrategyRejected({ run }: { run: StrategyRun }) {
  const lead =
    run.attempts > 1
      ? `系統檢查後發現以下問題（AI 一共寫了 ${run.attempts} 次，仍未通過）：`
      : "系統檢查後發現以下問題：";
  return (
    <section className="lab-rejected" role="status">
      <h3 className="lab-subheading">AI 的提案不合規定，沒有執行回測</h3>
      <p className="note">{lead}</p>
      <ul className="lab-error-list">
        {run.errors.length === 0 && <li>沒有收到可用的提案內容</li>}
        {run.errors.map((error, index) => (
          <li key={`${index}-${error}`}>{error}</li>
        ))}
      </ul>
    </section>
  );
}

/** The fixed-rule verdict: the level, the headline, the checks and the caveats. */
export function StrategyVerdictCard({ verdict }: { verdict: StrategyVerdict }) {
  return (
    <section className={`lab-verdict lab-verdict-${levelTone(verdict.level)}`} aria-label="判定">
      <span className="lab-badge">{LEVEL_TEXT[verdict.level]}</span>
      <h3 className="lab-subheading">{verdict.headline}</h3>
      <ul className="lab-check-list">
        {verdict.checks.map((check) => (
          <li className={check.ok ? "lab-check-ok" : "lab-check-no"} key={check.code}>
            <span aria-hidden="true">{check.ok ? "✓" : "✕"}</span>
            <span className="sr-only">{check.ok ? "符合：" : "不符合："}</span>
            {check.text}
          </li>
        ))}
      </ul>
      {verdict.caveats.length > 0 && (
        <ul className="lab-caveat-list">
          {verdict.caveats.map((caveat, index) => (
            <li key={`${index}-${caveat}`}>{caveat}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Why the test starts later than the stored history does (empty string when it does not). */
export function limitedText(result: StrategyResult): string {
  if (result.limited_by.length === 0) return "";
  const names = result.limited_by.map((item) => `「${item.label}」`).join("、");
  const day = result.limited_by[0].first_day;
  const tail =
    result.history_dates === null
      ? ""
      : `（全部歷史有 ${result.history_dates} 個取樣日）`;
  return `${names}從 ${day} 才有資料，所以這個策略從那天開始回測${tail}。`;
}

/** How the held list did in each rising and falling stretch of the market. */
function PhaseTable({
  phases,
  weighting,
  averaged,
}: {
  phases: MarketPhase[];
  weighting?: "cap" | "equal" | null;
  /** More than one starting week: show the range next to the average. */
  averaged: boolean;
}) {
  const series = weighting === "equal" ? "流動股等權重" : "流動股市值加權";
  return (
    <div className="lab-table-scroll">
      <table className="lab-horizon-table">
        <caption>大盤上漲與下跌分段的表現（大盤＝{series}）</caption>
        <thead>
          <tr>
            <th>走勢</th>
            <th>期間</th>
            <th>大盤</th>
            <th>策略</th>
            <th>超額</th>
          </tr>
        </thead>
        <tbody>
          {phases.map((phase) => (
            <tr key={phase.start}>
              <td>{phase.direction === "up" ? "上漲" : "下跌"}</td>
              <td>
                <span className="num">{phase.start}</span> 到 <span className="num">{phase.end}</span>
              </td>
              <td>
                <span className={`num ${toneOf(phase.market_return_pct)}`}>
                  {formatSignedPct(phase.market_return_pct)}
                </span>
              </td>
              <td>
                <span className={`num ${toneOf(phase.strategy_return_pct)}`}>
                  {formatSignedPct(phase.strategy_return_pct)}
                </span>
                {averaged && phase.strategy_min_pct != null && phase.strategy_max_pct != null && (
                  <span className="note num">
                    {" "}
                    （{formatSignedPct(phase.strategy_min_pct)} 到{" "}
                    {formatSignedPct(phase.strategy_max_pct)}）
                  </span>
                )}
              </td>
              <td>
                <span className={`num ${toneOf(phase.excess_pct)}`}>
                  {formatSignedPct(phase.excess_pct)}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "已等 N 秒", counted from `since` (epoch ms) and updated every second. */
export function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  // The ticking number is visual only: it must not be announced every second.
  return (
    <span className="num" aria-live="off">
      {elapsedText(now - since)}
    </span>
  );
}

function PickList({ picks }: { picks: StrategyPick[] }) {
  return (
    <ul className="lab-pick-list">
      {picks.map((pick) => (
        <li key={pick.symbol}>
          <Link href={`/stock/${pick.symbol}`}>
            {pick.name}（{shortCode(pick.symbol)}）
          </Link>
          <WatchlistStar symbol={pick.symbol} variant="icon" />
        </li>
      ))}
    </ul>
  );
}

/** The measured result of one run: the sample, the curve, the horizons and the latest list. */
export function StrategyNumbers({ result, name }: { result: StrategyResult; name?: string }) {
  const defence = result.latest_defensive_picks ?? [];
  const curve = result.curve;
  const offsetsLine = describeOffsets(result.offsets);
  return (
    <section className="lab-numbers" aria-label="回測數字">
      <p className="note">
        回測期間 <span className="num">{result.first_day}</span> 到{" "}
        <span className="num">{result.last_day}</span>，共{" "}
        <span className="num">{result.sample_dates}</span> 個取樣日；其中{" "}
        <span className="num">{result.dates_with_picks}</span> 個選得出足夠的股票，平均每次{" "}
        <span className="num">{result.avg_picks.toFixed(1)}</span> 檔。
      </p>
      {result.limited_by.length > 0 && (
        <p className="note lab-limited">
          {limitedText(result)}
        </p>
      )}
      {curve && (
        <>
          <dl className="lab-stat-grid">
            <div className="lab-stat">
              <dt>期間報酬（已扣成本）</dt>
              <dd>
                <span className={`num ${toneOf(curve.total_return_pct)}`}>
                  {formatSignedPct(curve.total_return_pct)}
                </span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>同期全體流動股平均</dt>
              <dd>
                <span className={`num ${toneOf(curve.benchmark_return_pct)}`}>
                  {formatSignedPct(curve.benchmark_return_pct)}
                </span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>超額報酬</dt>
              <dd>
                <span className={`num ${toneOf(curve.excess_return_pct)}`}>
                  {formatSignedPct(curve.excess_return_pct)}
                </span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>最大回落</dt>
              <dd>
                <span className="num">{formatSignedPct(curve.max_drawdown_pct)}</span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>全體平均的最大回落</dt>
              <dd>
                <span className="num">{formatSignedPct(curve.benchmark_max_drawdown_pct)}</span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>贏過平均的期間比例</dt>
              <dd>
                <span className="num">
                  {formatShare(curve.period_win_share)}（共 {curve.periods} 期）
                </span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>每次換股比例</dt>
              <dd>
                <span className="num">{formatShare(curve.avg_turnover)}</span>
              </dd>
            </div>
            <div className="lab-stat">
              <dt>累計交易成本</dt>
              <dd>
                <span className="num">{curve.cost_paid_pct.toFixed(2)}%</span>
              </dd>
            </div>
          </dl>
          {offsetsLine && <p className="note">{offsetsLine}</p>}
          <PresetCurve curve={curve} label={name ?? "策略回測"} />
        </>
      )}
      {!curve && <p className="note">選得出股票的日子太少，畫不出資金曲線。</p>}
      {result.market_timing && (
        <p className="note">{describeTiming(result.market_timing, defence.length > 0)}</p>
      )}
      {result.phases && result.phases.length > 0 && (
        <PhaseTable
          phases={result.phases}
          weighting={result.market_weighting}
          averaged={offsetsLine !== null}
        />
      )}
      {result.horizons.length > 0 && (
        <div className="lab-table-scroll">
          <table className="lab-horizon-table">
            <caption>不同持有天數的平均表現（每個取樣日買進後持有）</caption>
            <thead>
              <tr>
                <th>持有天數</th>
                <th>取樣日數</th>
                <th>平均報酬</th>
                <th>平均超額</th>
                <th>贏過平均的比例</th>
                <th>前段超額</th>
                <th>後段超額</th>
                <th>下跌期間的超額</th>
              </tr>
            </thead>
            <tbody>
              {result.horizons.map((row) => (
                <tr key={row.horizon}>
                  <td>
                    <span className="num">{row.horizon} 個交易日</span>
                  </td>
                  <td>
                    <span className="num">{row.dates}</span>
                  </td>
                  <td>
                    <span className="num">{formatSignedPct(row.raw_return_pct)}</span>
                  </td>
                  <td>
                    <span className={`num ${toneOf(row.excess_pct)}`}>
                      {formatSignedPct(row.excess_pct)}
                    </span>
                  </td>
                  <td>
                    <span className="num">{formatShare(row.win_share)}</span>
                  </td>
                  <td>
                    <span className="num">{formatSignedPct(row.excess_early_pct)}</span>
                  </td>
                  <td>
                    <span className="num">{formatSignedPct(row.excess_late_pct)}</span>
                  </td>
                  <td>
                    <span className="num">{formatSignedPct(row.excess_down_market_pct)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <section className="lab-picks" aria-label="最新名單">
        <h3 className="lab-subheading">最新一個取樣日（{result.as_of}）會選出的股票</h3>
        {result.market_timing && !result.market_timing.latest_invested && (
          <>
            <p className="note">
              依大盤擇時規則，這一天應{defence.length > 0 ? "持有下面的防守名單" : "持有現金"}
              ；最後一份清單只是符合原本條件的股票。
            </p>
            {defence.length > 0 && <PickList picks={defence} />}
          </>
        )}
        {result.latest_picks.length === 0 ? (
          <p className="note">這一天沒有股票符合條件。</p>
        ) : (
          <PickList picks={result.latest_picks} />
        )}
        <p className="note">這是條件在過去某一天的篩選結果，不是買進建議。</p>
      </section>
      {result.notes.map((note, index) => (
        <p className="note" key={`${index}-${note}`}>
          {note}
        </p>
      ))}
    </section>
  );
}

/** One run from top to bottom: the goal, the rules, the waiting or failing state, the result. */
export function StrategyRunView({ run }: { run: StrategyRun }) {
  const oldRule = isOldMarketRule(run);
  const inSample = inSampleNote(run.spec);
  return (
    <article className="lab-run">
      {run.goal && <p className="lab-goal">你的需求：{run.goal}</p>}
      {run.status === "rejected" ? (
        <StrategyRejected run={run} />
      ) : (
        <>
          {run.spec && <StrategyRules spec={run.spec} oldTiming={oldRule} />}
          {oldRule && <p className="note">{OLD_RULE_NOTE}</p>}
          {isPending(run.status) && (
            <p className="lab-status" role="status">
              {STATUS_TEXT[run.status]}：系統正在用固定的回測程式計算，通常{WAIT_ESTIMATE}，
              <Elapsed since={Date.parse(run.created_at)} />。
            </p>
          )}
          {run.status === "failed" && (
            <p className="lab-status lab-status-bad" role="alert">
              回測沒有完成：{run.error ?? "原因不明"}
            </p>
          )}
          {run.status === "done" && run.verdict && <StrategyVerdictCard verdict={run.verdict} />}
          {run.status === "done" && inSample && <p className="note">{inSample}</p>}
          {run.status === "done" && run.result && (
            <StrategyNumbers result={run.result} name={run.spec?.name} />
          )}
        </>
      )}
    </article>
  );
}
