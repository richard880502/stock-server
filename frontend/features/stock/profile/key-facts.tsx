"use client";

import { useScreenerMeta } from "@/features/screener/use-screener-meta";
import type { StockFactors } from "@/lib/api/profile";
import { emptyReason, formatSignedPercent, priceFacts, rankText, scoreBars } from "./model";
import { DataDate, Tile, TileGrid } from "./parts";

export function KeyFactsSkeleton() {
  return <span className="skeleton block" aria-hidden="true" style={{ height: 44 }} />;
}

/** Above the tabs: price position first, screener highlights, then the collapsed rank and 0-100 scores. */
export function KeyFacts({ factors }: { factors: StockFactors }) {
  const { meta } = useScreenerMeta();
  const entry = factors.entry;
  if (!entry) {
    return (
      <p className="pf-keyfacts-empty" role="status">
        {emptyReason("factors", factors.notice)}
      </p>
    );
  }
  const rank = rankText(entry.rank, factors.universe);
  const bars = scoreBars(entry, meta);
  return (
    <div className="pf-keyfacts" aria-label="重點事實">
      <TileGrid>
        {priceFacts(entry).map((fact) => (
          <Tile
            key={fact.key}
            label={fact.label}
            tone={fact.tone}
            value={
              fact.value === null ? <span className="pf-value-missing">無資料</span> : formatSignedPercent(fact.value)
            }
            note={fact.note}
          />
        ))}
      </TileGrid>
      <DataDate>選股快照資料日 {factors.data_through ?? "無資料"}；均線、高點與漲跌以還原收盤價計算</DataDate>
      {(entry.highlights.length > 0 || entry.flags.length > 0) && (
        <ul className="pf-chips">
          {entry.highlights.map((text) => (
            <li key={text} className="pf-fact">
              {text}
            </li>
          ))}
          {entry.flags.map((flag) => (
            <li key={flag} className="pf-fact warn">
              {flag === "disposition" ? "處置股" : flag === "attention" ? "注意股" : flag}
            </li>
          ))}
        </ul>
      )}
      {(rank || bars.length > 0) && (
        <details className="pf-rank">
          <summary>{rank ?? "多因子參考排名：未列入排名"}</summary>
          {bars.length > 0 ? (
            <ul className="pf-scores" aria-label="因子分數（0-100）">
              {bars.map((bar) => (
                <li key={bar.key}>
                  <span className="pf-score-label">{bar.label}</span>
                  <span
                    className="pf-bar"
                    role="meter"
                    aria-label={bar.label}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.round(bar.value)}
                  >
                    <span className="pf-bar-fill" style={{ width: `${Math.min(100, Math.max(0, bar.value))}%` }} />
                  </span>
                  <span className="pf-score-value num">{Math.round(bar.value)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="pf-reason">沒有因子分數。</p>
          )}
        </details>
      )}
    </div>
  );
}
