import { Fragment } from "react";
import type { ScreenerStudyReport, StudySelectionRecord } from "@/lib/api/types";
import { PresetCurve } from "./preset-curve";
import {
  formatShare,
  formatStudyPct,
  presetCurve,
  presetRecord,
  presetSizes,
  selectionVerdict,
  VERDICT_TEXT,
  verdictTone,
} from "./study-model";

/** The line about the sample dates after the rules were designed; says so when there are none. */
function AfterDesignLine({ record }: { record: StudySelectionRecord }) {
  if (!record.designed_on) return null;
  const dates = record.after_design_dates;
  const excess = record.excess_after_design_pct;
  if (typeof dates !== "number" || dates <= 0 || typeof excess !== "number") {
    return <span className="num">訂下條件後還沒有可計算的取樣日</span>;
  }
  const tone = excess > 0 ? "tone-up" : excess < 0 ? "tone-down" : "tone-flat";
  return (
    <span className="num">
      訂下條件後的 {dates} 個取樣日：平均超額 <span className={tone}>{formatStudyPct(excess)}</span>
    </span>
  );
}

/** How far the picks had already risen on the sessions before they were picked; nothing for old reports. */
function EntryRiseLine({ record, report }: { record: StudySelectionRecord; report: ScreenerStudyReport }) {
  const entry20 = record.entry_ret_20d_pct;
  if (typeof entry20 !== "number") return null;
  const entry60 = record.entry_ret_60d_pct;
  const universe = report.universe_entry_ret_pct;
  const universe20 = universe?.["20"];
  const universe60 = universe?.["60"];
  const has60 = typeof entry60 === "number";
  const hasUniverse = typeof universe20 === "number";
  const hasUniverse60 = hasUniverse && has60 && typeof universe60 === "number";
  const gap = entry20 - (typeof universe20 === "number" ? universe20 : 0);
  const closing =
    gap >= 10
      ? "屬於已經漲了一段才入選的名單。"
      : gap <= 3
        ? "入選時大多還沒明顯上漲。"
        : "入選時已經小漲。";
  return (
    <p className="note sc-record-entry">
      選出當下，名單內的股票前 20 個交易日已漲跌 <span className="num">{formatStudyPct(entry20, 1)}</span>
      {has60 ? (
        <>
          、前 60 個交易日 <span className="num">{formatStudyPct(entry60, 1)}</span>
        </>
      ) : null}
      {hasUniverse ? (
        <>
          （同期全體流動股 <span className="num">{formatStudyPct(universe20, 1)}</span>
          {hasUniverse60 ? (
            <>
              ／<span className="num">{formatStudyPct(universe60, 1)}</span>
            </>
          ) : null}
          ）
        </>
      ) : null}
      。{closing}
    </p>
  );
}

/** The preset's record at longer list sizes; nothing when the report has no such rows. */
function SizesLine({
  report,
  presetKey,
  horizon,
}: {
  report: ScreenerStudyReport;
  presetKey: string;
  horizon: number;
}) {
  const rows = presetSizes(report, presetKey, horizon);
  if (rows.length === 0) return null;
  return (
    <span className="num sc-record-sizes">
      名單放寬：
      {rows.map((row, index) => {
        const tone = row.excess_pct > 0 ? "tone-up" : row.excess_pct < 0 ? "tone-down" : "tone-flat";
        const label =
          row.avg_count < row.top_n * 0.9
            ? `前 ${row.top_n} 檔（實際平均 ${Math.round(row.avg_count)} 檔）`
            : `前 ${row.top_n} 檔`;
        return (
          <Fragment key={row.top_n}>
            {index > 0 ? "、" : null}
            {label} <span className={tone}>{formatStudyPct(row.excess_pct)}</span>（勝率 {formatShare(row.win_share)}）
          </Fragment>
        );
      })}
    </span>
  );
}

/** The selected preset's past record at 20 and 60 sessions; nothing until a record exists. */
export function PresetRecord({
  report,
  presetKey,
  presetLabel,
}: {
  report: ScreenerStudyReport | null;
  presetKey: string | null;
  presetLabel: string | null;
}) {
  const record20 = presetRecord(report, presetKey, 20);
  const record60 = presetRecord(report, presetKey, 60);
  if (!report || !presetKey || (!record20 && !record60)) return null;

  const records = [record20, record60].filter((row): row is NonNullable<typeof row> => row !== null);
  const main = record20 ?? record60;
  if (!main) return null;
  const verdict = selectionVerdict(main);
  const curve = presetCurve(report, presetKey);
  /** Set when any record of this preset was designed after looking at the history. */
  const designedOn = records.find((row) => row.designed_on)?.designed_on ?? null;

  return (
    <section className="sc-record" aria-label={`${presetLabel ?? "策略"}的過去表現`}>
      <div className="sc-record-head">
        <h3 className="sc-record-title">過去表現</h3>
        <span className={`sc-record-verdict tone-${verdictTone(verdict)}`}>
          {VERDICT_TEXT[verdict]}
          {designedOn ? "（樣本內）" : null}
        </span>
      </div>
      {designedOn && (
        <p className="note sc-record-insample">
          {`這組條件是 ${designedOn} 看過這段歷史資料後才訂的，所以下面的成績屬於「樣本內」，會偏樂觀；真正的考驗是訂下條件之後的日子。`}
        </p>
      )}
      <EntryRiseLine record={main} report={report} />
      <dl className="sc-record-grid">
        {records.map((record) => (
          <div className="sc-record-item" key={record.horizon}>
            <dt>持有 {record.horizon} 個交易日</dt>
            <dd>
              <strong
                className={`num ${record.excess_pct > 0 ? "tone-up" : record.excess_pct < 0 ? "tone-down" : "tone-flat"} sc-record-main`}
              >
                {formatStudyPct(record.excess_pct)}
              </strong>
              <span className="sc-record-cap">平均超額報酬（比全體流動股平均）</span>
              <span className="num">
                勝率 {formatShare(record.win_share)}（{record.dates} 個取樣日）
              </span>
              <span className="num">
                前段 {formatStudyPct(record.excess_early_pct)} · 後段 {formatStudyPct(record.excess_late_pct)}
              </span>
              <SizesLine report={report} presetKey={presetKey} horizon={record.horizon} />
              {record.independent_net_excess_pct !== null && (
                <span className="num">
                  不重疊 {record.independent_dates} 期、扣成本後 {formatStudyPct(record.independent_net_excess_pct)}，勝率{" "}
                  {formatShare(record.independent_win_share)}
                </span>
              )}
              {typeof record.down_market_dates === "number" &&
                record.down_market_dates > 0 &&
                record.raw_down_market_pct !== null &&
                record.raw_down_market_pct !== undefined && (
                  <span className="num">
                    大盤下跌的 {record.down_market_dates} 個取樣日：名單本身平均{" "}
                    <span
                      className={`num ${
                        record.raw_down_market_pct > 0
                          ? "tone-up"
                          : record.raw_down_market_pct < 0
                            ? "tone-down"
                            : "tone-flat"
                      }`}
                    >
                      {formatStudyPct(record.raw_down_market_pct)}
                    </span>
                    ，比平均 {formatStudyPct(record.excess_down_market_pct)}
                  </span>
                )}
              <AfterDesignLine record={record} />
            </dd>
          </div>
        ))}
      </dl>
      {curve && <PresetCurve curve={curve} label={presetLabel ?? "這份名單"} />}
      <p className="note sc-record-note">
        取每個取樣日排序前 {report.params.top_n} 檔、隔一個交易日收盤買進計算；樣本期間 {report.params.first_day} 至{" "}
        {report.params.last_day}。過去表現不代表未來，超額為正時大盤下跌仍可能虧損。
      </p>
    </section>
  );
}
