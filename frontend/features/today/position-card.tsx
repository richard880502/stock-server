"use client";

import { Card } from "@/components/card";
import { getMarketPosition, type MarketPosition } from "@/lib/api/market-position";
import { formatNumber, today } from "@/lib/format";
import { usePolled } from "@/features/paper/use-paper-data";
import { averageMarks, positionSentence } from "./position-model";
import { CardError, CardSkeleton, MoreLink } from "./today-parts";

export function PositionBody({ position }: { position: MarketPosition }) {
  if (position.latest_close === null) {
    return <p className="note">指數歷史還在回補，收盤後更新。</p>;
  }
  return (
    <>
      <div className="today-score">
        <strong className="today-score-num num">{formatNumber(position.latest_close, 0)}</strong>
        <span className="today-score-unit">加權指數</span>
      </div>
      <p className="today-position-sentence">{positionSentence(position)}</p>
      <ul className="today-averages" aria-label="均線位置">
        {averageMarks(position).map((mark) => (
          <li key={mark.window} className="today-average">
            <span className="today-average-label">{mark.label}</span>
            <span className={mark.tone === "flat" ? "" : `text-${mark.tone}`}>
              {mark.state} <span className="num">{mark.distance}</span>
            </span>
          </li>
        ))}
      </ul>
      <p className="today-meta">資料日期 {position.latest_date}</p>
    </>
  );
}

export function PositionCard() {
  const asOf = today();
  const resource = usePolled(`today-position|${asOf}`, (signal) => getMarketPosition("TW", asOf, { signal }));
  const data = resource.data;
  return (
    <Card title="大盤位置" className="today-card">
      {resource.error ? (
        <CardError message={resource.error.message} onRetry={resource.reload} />
      ) : !data ? (
        <CardSkeleton label="大盤位置載入中" />
      ) : (
        <PositionBody position={data} />
      )}
      <MoreLink href="/market">看市場 →</MoreLink>
    </Card>
  );
}
