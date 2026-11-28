"use client";

import { Card } from "@/components/card";
import { useNow } from "@/features/terminal/rail-now";
import type { StockCrowd, StockMedia } from "@/lib/api/sentiment";
import { LayerError, LayerSkeleton, LevelChip, Metric, MiniBars, ShareBar, SuddenBadge } from "./parts";
import {
  attentionLine,
  categoryChips,
  COVERAGE_NOTE,
  countText,
  dataThroughLabel,
  divergenceLine,
  headlineLabel,
  historyBars,
  moodShares,
  relativeTime,
  safeUrl,
  SECTION_SUB,
  sourceHost,
  toneShares,
  visibleLabel,
  windowLabel,
} from "./sentiment-model";
import { bothUnavailable, useStockSentiment, type Layer } from "./use-sentiment";

type Props = { now: Date | null };

export function MediaBody({ data, now }: { data: StockMedia } & Props) {
  const today = data.today;
  const windowed = data.window;
  const label = windowLabel(today, data.as_of, now);
  const line = attentionLine(today?.count, data.attention, label);
  const through = dataThroughLabel(data.data_through, now);
  const headlines = (data.headlines ?? []).slice(0, 8);
  const coverage = data.coverage ? COVERAGE_NOTE[data.coverage] : null;
  const tone = toneShares(windowed);
  const toneLabel = tone.enough ? visibleLabel(data.tone?.label, data.tone?.sample ?? tone.total) : null;
  return (
    <>
      <div className="sent-metrics">
        <Metric label={`${label}則數`} value={countText(today?.count)} hint={today?.sources != null ? `${today.sources} 個來源` : null} />
        <Metric label="近 7 日則數" value={countText(windowed?.count)} hint={windowed?.sources != null ? `${windowed.sources} 個來源` : null} />
      </div>
      <p className="sent-attention">
        <LevelChip level={data.attention?.level} />
        {line && <span>{line}</span>}
      </p>
      <ShareBar title="近 7 日語氣" shares={tone} label={toneLabel} />
      <MiniBars title="近 30 日每日則數" bars={historyBars(data.history, (row) => row.count)} unit="則" />
      {coverage && <p className="sent-coverage note">{coverage}</p>}
      {headlines.length > 0 && (
        <ul className="sent-headlines" aria-label="最新報導">
          {headlines.map((item, index) => {
            const href = safeUrl(item.url);
            const title = item.title?.trim() || "（無標題）";
            return (
              <li key={item.id ?? index}>
                {href ? (
                  <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`${title}（另開新視窗）`}>
                    {title}
                  </a>
                ) : (
                  <span>{title}</span>
                )}
                <span className="sent-headline-meta">
                  {sourceHost(item.source, item.url)} · {relativeTime(item.published_at, now)}
                  <span className="chip plain sent-chip small">{headlineLabel(item.label)}</span>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {data.notice && <p className="sent-note">{data.notice}</p>}
      {through && <p className="today-meta">{through}</p>}
    </>
  );
}

export function CrowdBody({ data, now }: { data: StockCrowd } & Props) {
  const today = data.today;
  const windowed = data.window;
  const label = windowLabel(today, data.as_of, now);
  const line = attentionLine(today?.posts, data.attention, label);
  const through = dataThroughLabel(data.data_through, now);
  const mood = moodShares(windowed);
  const moodLabel = mood.enough ? visibleLabel(data.mood?.label, data.mood?.sample ?? mood.total) : null;
  const chips = categoryChips(data.categories);
  return (
    <>
      <p className="sent-source">來源：PTT 股板</p>
      <div className="sent-metrics">
        <Metric label={`${label}討論篇數`} value={countText(today?.posts)} />
        <Metric label="近 7 日篇數" value={countText(windowed?.posts)} />
      </div>
      <p className="sent-attention">
        <LevelChip level={data.attention?.level} />
        {data.attention?.sudden === true && <SuddenBadge />}
        {line && <span>{line}</span>}
      </p>
      <ShareBar title="近 7 日推／噓" shares={mood} label={moodLabel} />
      {chips.length > 0 && (
        <ul className="sent-categories" aria-label="討論類別">
          {chips.map((chip) => (
            <li key={chip.name} className="chip plain sent-chip">
              {chip.name} <span className="mono">{chip.count}</span>
            </li>
          ))}
        </ul>
      )}
      <MiniBars title="近 30 日每日篇數" bars={historyBars(data.history, (row) => row.posts)} unit="篇" />
      <p className="sent-note">只顯示統計數字，不顯示貼文內容。</p>
      {data.notice && <p className="sent-note">{data.notice}</p>}
      {through && <p className="today-meta">{through}</p>}
    </>
  );
}

function LayerCard<T>({
  title,
  sub,
  className,
  layer,
  render,
}: {
  title: string;
  sub: string;
  className: string;
  layer: Layer<T>;
  render: (data: T) => React.ReactNode;
}) {
  const { view } = layer;
  if (view.phase === "unavailable") return null;
  return (
    <Card title={title} sub={sub} className={`sent-card ${className}`}>
      {view.phase === "loading" ? (
        <LayerSkeleton label={`${title}載入中`} />
      ) : view.phase === "error" ? (
        <LayerError message={view.message} onRetry={layer.reload} />
      ) : (
        render(view.data)
      )}
    </Card>
  );
}

/** The 輿論 section's content, given the two layers. Renders nothing when both are unavailable. */
export function StockSentimentView({ media, crowd, now }: { media: Layer<StockMedia>; crowd: Layer<StockCrowd> } & Props) {
  if (bothUnavailable(media.view, crowd.view)) return null;
  const divergence =
    media.view.phase === "ready" && crowd.view.phase === "ready"
      ? divergenceLine(media.view.data.attention, crowd.view.data.attention)
      : null;
  const single = media.view.phase === "unavailable" || crowd.view.phase === "unavailable";
  return (
    <>
      <div className="section-title">
        <h2>輿論</h2>
        <p>{SECTION_SUB}</p>
      </div>
      <div className={`sent-grid${single ? " single" : ""}`}>
        <LayerCard title="媒體面" sub="新聞報導" className="sent-media" layer={media} render={(data) => <MediaBody data={data} now={now} />} />
        <LayerCard title="群眾面" sub="股板討論（輔助）" className="sent-crowd" layer={crowd} render={(data) => <CrowdBody data={data} now={now} />} />
      </div>
      {divergence && <p className="sent-divergence">{divergence}</p>}
    </>
  );
}

/** Stateful wrapper for the stock page. */
export function StockSentiment({ state }: { state: ReturnType<typeof useStockSentiment> }) {
  const now = useNow(60_000);
  return <StockSentimentView media={state.media} crowd={state.crowd} now={now} />;
}
