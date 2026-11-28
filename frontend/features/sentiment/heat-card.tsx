"use client";

import Link from "next/link";
import { Card } from "@/components/card";
import { useNow } from "@/features/terminal/rail-now";
import type { MarketCrowd, MarketCrowdRow, MarketMedia, MarketMediaRow } from "@/lib/api/sentiment";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { LevelChip, SuddenBadge } from "./parts";
import {
  dataThroughLabel,
  DISCLAIMER,
  levelFromZ,
  normalizeLevel,
  MIN_SAMPLE,
  percent,
  sentimentHref,
  heatTitle,
  visibleLabel,
  type LayerView,
  type Level,
} from "./sentiment-model";
import { bothUnavailable, useMarketSentiment, type Layer } from "./use-sentiment";

const ROWS = 5;

const rowLevel = (row: MarketMediaRow): Level => (row.level != null ? normalizeLevel(row.level) : levelFromZ(row.z));

/** True when the list has rows and none can be compared with its own usual level yet. */
export function baselinePending(rows: MarketMediaRow[] | null | undefined): boolean {
  const shown = (rows ?? []).slice(0, ROWS);
  return shown.length > 0 && shown.every((row) => rowLevel(row) === "unknown");
}

export function MediaRows({ rows }: { rows: MarketMediaRow[] }) {
  if (rows.length === 0) return <p className="note">目前沒有收錄到新聞。</p>;
  return (
    <ol className="heat-rows">
      {rows.slice(0, ROWS).map((row) => {
        const tone = visibleLabel(row.label, row.sample);
        const level = rowLevel(row);
        return (
          <li key={row.symbol}>
            <Link href={sentimentHref(row.symbol)}>
              <span className="heat-name">
                {row.name || row.symbol} <span className="mono heat-num">{row.symbol.replace(/\.TWO?$/i, "")}</span>
              </span>
              <span className="heat-num">{row.count != null ? `${row.count} 則` : "—"}</span>
              {/* No baseline yet (the first days after launch): one footer note, not a chip per row. */}
              {level !== "unknown" && <LevelChip level={level} />}
              {tone && <span className="heat-tone">語氣{tone}</span>}
            </Link>
          </li>
        );
      })}
    </ol>
  );
}

export function CrowdRows({ rows }: { rows: MarketCrowdRow[] }) {
  if (rows.length === 0) return <p className="note">目前沒有收錄到討論。</p>;
  return (
    <ol className="heat-rows">
      {rows.slice(0, ROWS).map((row) => (
        <li key={row.symbol}>
          <Link href={sentimentHref(row.symbol)}>
            <span className="heat-name">
              {row.name || row.symbol} <span className="mono heat-num">{row.symbol.replace(/\.TWO?$/i, "")}</span>
            </span>
            <span className="heat-num">{row.posts != null ? `${row.posts} 篇` : "—"}</span>
            {row.sudden === true && <SuddenBadge />}
            {/* The API sends push_ratio null when the vote sample is under 5. */}
            {typeof row.push_ratio === "number" && Number.isFinite(row.push_ratio) && (
              <span className="heat-tone">推 {percent(row.push_ratio)}</span>
            )}
          </Link>
        </li>
      ))}
    </ol>
  );
}

function HeatList<T>({
  title,
  layer,
  label,
  render,
}: {
  title: string;
  layer: Layer<T>;
  label: string;
  render: (data: T) => React.ReactNode;
}) {
  const view: LayerView<T> = layer.view;
  if (view.phase === "unavailable") return null;
  return (
    <div className="heat-list">
      <h3>{title}</h3>
      {view.phase === "loading" ? (
        <CardSkeleton label={label} lines={5} />
      ) : view.phase === "error" ? (
        <CardError message={view.message} onRetry={layer.reload} />
      ) : (
        render(view.data)
      )}
    </div>
  );
}

export function HeatCardView({ media, crowd, now }: { media: Layer<MarketMedia>; crowd: Layer<MarketCrowd>; now: Date | null }) {
  if (bothUnavailable(media.view, crowd.view)) return null;
  const single = media.view.phase === "unavailable" || crowd.view.phase === "unavailable";
  const times = [
    media.view.phase === "ready" ? media.view.data.data_through : null,
    crowd.view.phase === "ready" ? crowd.view.data.data_through : null,
  ].filter((value): value is string => Boolean(value));
  const latest = times.sort().at(-1);
  const through = dataThroughLabel(latest, now);
  const pending = media.view.phase === "ready" && baselinePending(media.view.data.most_covered);
  return (
    <Card title="輿論熱度" sub={`媒體報導與股板討論的關注度；${DISCLAIMER}`} className="today-card today-heat">
      <div className={`heat-grid${single ? " single" : ""}`}>
        <HeatList
          title={heatTitle("媒體報導最多", media.view.phase === "ready" ? media.view.data : null, now)}
          layer={media}
          label="媒體報導載入中"
          render={(data) => <MediaRows rows={data.most_covered ?? []} />}
        />
        <HeatList
          title={heatTitle("股板討論最多", crowd.view.phase === "ready" ? crowd.view.data : null, now)}
          layer={crowd}
          label="股板討論載入中"
          render={(data) => <CrowdRows rows={data.most_discussed ?? []} />}
        />
      </div>
      <p className="today-meta">
        {through ? `${through}。` : ""}語氣與推噓比例在樣本不足 {MIN_SAMPLE} 則時不顯示。
        {pending ? "「與平常相比」需累積 5 個完整日的資料後才顯示。" : ""}
      </p>
    </Card>
  );
}

export function HeatCard() {
  const { media, crowd } = useMarketSentiment();
  const now = useNow(60_000);
  return <HeatCardView media={media} crowd={crowd} now={now} />;
}
