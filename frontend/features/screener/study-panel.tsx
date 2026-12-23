"use client";

import { useState, type CSSProperties } from "react";
import { ChevronDownIcon } from "@/components/icons";
import type { ScreenerMeta, ScreenerStudyResponse } from "@/lib/api/types";
import { COMPOSITE_LABEL } from "./screener-model";
import {
  bucketBars,
  formatIc,
  formatShare,
  formatStudyPct,
  icInconsistent,
  thinSample,
  STUDY_HORIZONS,
  studyRows,
  type StudySort,
} from "./study-model";

const SORTS: { value: StudySort; label: string }[] = [
  { value: "t", label: "顯著程度" },
  { value: "ic", label: "IC" },
  { value: "spread", label: "高低組差距" },
  { value: "positive", label: "正向比例" },
];

/** Tone class for a signed figure; 0 and missing values stay neutral. */
const toneClass = (value: number | null): string =>
  value === null || value === 0 ? "" : value > 0 ? "tone-up" : "tone-down";

/** The factor study panel (因子成效): how each metric scored in the past, behind one collapsed disclosure. */
export function StudyPanel({
  study,
  meta,
}: {
  study: ScreenerStudyResponse | null;
  meta: ScreenerMeta | null;
}) {
  const [horizon, setHorizon] = useState(20);
  const [sort, setSort] = useState<StudySort>("t");
  const report = study?.report;
  if (!study || !report) return null;

  const rows = studyRows(report, horizon, sort);
  const notes = study.notes ?? [];
  const labelFor = (key: string, kind: string): string => {
    if (kind === "score") {
      if (key === "composite") return COMPOSITE_LABEL;
      return meta?.factors.find((factor) => factor.key === key)?.label ?? key;
    }
    return meta?.metrics.find((metric) => metric.key === key)?.label ?? key;
  };

  return (
    <section className="card sc-study" aria-labelledby="sc-study-title">
      <details className="disclosure sc-study-details">
        <summary>
          <span id="sc-study-title">因子成效：哪些指標過去真的有用</span>
          <ChevronDownIcon size={16} />
        </summary>
        <div className="disclosure-body">
          <p className="note">
            每個指標把當天的流動股票由低到高分成 {report.params.buckets} 組，看之後的報酬。IC
            是指標排名與後續報酬排名的相關係數（−1 到 1，越遠離 0 越有鑑別力）；「高低組差距」是最高組減最低組的平均超額報酬。
          </p>
          <div className="sc-study-controls">
            <div className="segmented" role="radiogroup" aria-label="持有期間">
              {STUDY_HORIZONS.map((h) => (
                <button key={h} type="button" role="radio" aria-checked={h === horizon} onClick={() => setHorizon(h)}>
                  {h} 日
                </button>
              ))}
            </div>
            <div className="segmented" role="radiogroup" aria-label="排序">
              {SORTS.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  role="radio"
                  aria-checked={option.value === sort}
                  onClick={() => setSort(option.value)}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <div className="sc-study-scroll">
            <table className="data-table sc-study-table">
              <thead>
                <tr>
                  <th scope="col">指標</th>
                  <th scope="col">取樣日</th>
                  <th scope="col">IC</th>
                  <th scope="col">正向比例</th>
                  <th scope="col">前段 IC</th>
                  <th scope="col">後段 IC</th>
                  <th scope="col">五組超額報酬（低 → 高）</th>
                  <th scope="col">高低組差距</th>
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 ? (
                  <tr>
                    <td colSpan={8}>這個持有期間還沒有足夠的取樣日。</td>
                  </tr>
                ) : (
                  rows.map((record) => (
                    <tr key={`${record.kind}:${record.key}`}>
                      <th scope="row">
                        {labelFor(record.key, record.kind)}
                        {record.kind === "score" && <span className="sc-study-tag">分數</span>}
                        {icInconsistent(record) && <span className="sc-study-tag tone-warn">前後不一致</span>}
                        {thinSample(record) && <span className="sc-study-tag tone-warn">樣本少</span>}
                      </th>
                      <td className="num">{record.dates}</td>
                      <td className={`num ${toneClass(record.ic_mean)}`.trim()}>{formatIc(record.ic_mean)}</td>
                      <td className="num">{formatShare(record.ic_positive_share)}</td>
                      <td className="num">{formatIc(record.ic_early)}</td>
                      <td className="num">{formatIc(record.ic_late)}</td>
                      <td>
                        <div
                          className="sc-study-bars"
                          role="img"
                          aria-label={`五組平均超額報酬 ${record.bucket_excess_pct.map((value) => formatStudyPct(value)).join("、")}`}
                        >
                          {bucketBars(record.bucket_excess_pct).map((bar, i) => (
                            <span
                              key={i}
                              className={`sc-study-bar ${bar.positive ? "tone-up" : "tone-down"}`}
                              style={{ "--h": bar.height } as CSSProperties}
                            />
                          ))}
                        </div>
                      </td>
                      <td className={`num ${toneClass(record.spread_pct)}`.trim()}>{formatStudyPct(record.spread_pct)}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          <ul className="sc-study-notes">
            {notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        </div>
      </details>
    </section>
  );
}
