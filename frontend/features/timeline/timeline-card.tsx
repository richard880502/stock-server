"use client";

import { useState } from "react";
import { Card } from "@/components/card";
import { SegmentedControl } from "@/components/segmented-control";
import { safeUrl, sourceHost } from "@/features/sentiment/sentiment-model";
import type { StockTimeline, TimelineEntry, TimelineGroup, TimelineScope } from "@/lib/api/timeline";
import {
  basisNote,
  CATEGORY_TEXT,
  CAVEAT_NOTE,
  COLLAPSED_GROUPS,
  formatMoment,
  formatSession,
  LABEL_TEXT,
  leadSentence,
  medianSentence,
  moreStep,
  POLARITY_TEXT,
  priceLines,
  visibleGroups,
} from "./timeline-model";
import { FIRST_PAGE, MAX_PAGE, TIMELINE_DAYS, useStockTimeline } from "./use-timeline";

const SCOPES: { value: TimelineScope; label: string }[] = [
  { value: "official", label: "有公告的" },
  { value: "all", label: "全部報導" },
];

function Entry({ entry }: { entry: TimelineEntry }) {
  const official = entry.kind === "official";
  const href = official ? null : safeUrl(entry.url);
  const note = basisNote(entry);
  const category = entry.category ? CATEGORY_TEXT[entry.category] : null;
  return (
    <li className={`tl-entry ${official ? "is-official" : "is-media"}`}>
      <span className="tl-dot" aria-hidden="true" />
      <div className="tl-entry-body">
        <p className="tl-entry-head">
          <span className="chip plain tl-kind">{official ? "公司公告" : "媒體報導"}</span>
          <time dateTime={entry.at} className="mono tl-time">
            {formatMoment(entry.at)}
          </time>
          {official && entry.event_kind === "material" && category && category !== "其他" && (
            <span className="tl-tag">
              {category}
              {entry.polarity && entry.polarity !== "neutral" ? `・${POLARITY_TEXT[entry.polarity]}` : ""}
            </span>
          )}
        </p>
        {href ? (
          <a className="tl-title" href={href} target="_blank" rel="noopener noreferrer" aria-label={`${entry.title}（另開新視窗）`}>
            {entry.title}
          </a>
        ) : (
          <span className="tl-title">{entry.title}</span>
        )}
        <p className="tl-meta">
          {official ? entry.source : sourceHost(entry.source, entry.url)} · 歸入 {formatSession(entry.session)} 交易日
          {note && <span className="tl-basis"> · {note}</span>}
        </p>
      </div>
    </li>
  );
}

/** One group: the label and lead time, its entries oldest first, and the price beside it. */
export function GroupView({ group }: { group: TimelineGroup }) {
  const entries = [...(group.official ? [group.official] : []), ...group.media].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  const lead = leadSentence(group);
  const price = priceLines(group.price);
  return (
    <li className={`tl-group is-${group.kind}${group.label ? ` label-${group.label}` : ""}`}>
      {group.label && (
        <p className="tl-lead">
          <span className="chip tl-label">{LABEL_TEXT[group.label]}</span>
          {lead && <span>{lead}</span>}
        </p>
      )}
      <div className="tl-main">
        <ol className="tl-entries">
          {entries.map((entry) => (
            <Entry key={entry.key} entry={entry} />
          ))}
        </ol>
        {price.length > 0 && (
          <dl className="tl-price" aria-label="這組項目前後的股價表現">
            {price.map((line) => (
              <div key={line.key}>
                <dt>{line.label}</dt>
                <dd className={line.tone}>{line.text}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
    </li>
  );
}

function SummaryLine({ data }: { data: StockTimeline }) {
  const s = data.summary;
  const median = medianSentence(s.median_lead_hours);
  if (s.official_events === 0) {
    return <p className="tl-summary">近 {data.days} 天沒有這檔的重大訊息；下方只列媒體報導。</p>;
  }
  return (
    <p className="tl-summary">
      近 {data.days} 天有 {s.official_events} 則重大訊息，其中 {s.with_media} 則找得到相關報導：先見報 {s.media_first} 則、先公告 {s.official_first}{" "}
      則、同時 {s.simultaneous} 則{s.clarification > 0 && `、澄清媒體報導 ${s.clarification} 則`}
      {s.same_day > 0 && `、同日（先後不明）${s.same_day} 則`}。{median && `${median}（不含澄清、同日與時間不準的）。`}
    </p>
  );
}

function CrowdLine({ data }: { data: StockTimeline }) {
  const recent = data.crowd.slice(-5);
  if (recent.length === 0) return null;
  return (
    <p className="note tl-crowd">
      PTT 股板每日發文（只算原文篇數）：{recent.map((day) => `${formatSession(day.date)} ${day.posts} 篇`).join("、")}
    </p>
  );
}

/** The loaded timeline: summary, groups collapsed to the newest ones, show more, notes. */
export function TimelineBody({
  data,
  shown,
  onMore,
}: {
  data: StockTimeline;
  shown: number;
  onMore: () => void;
}) {
  const groups = visibleGroups(data.groups, shown);
  const more = moreStep(data.groups.length, data.total_groups, shown);
  return (
    <>
      <SummaryLine data={data} />
      <p className="note tl-caveat">{CAVEAT_NOTE}</p>
      {groups.length === 0 ? (
        <p className="note">這段期間沒有可列出的公告或報導。</p>
      ) : (
        <ol className="tl-groups" aria-label="公告與報導時間軸">
          {groups.map((group) => (
            <GroupView key={group.id} group={group} />
          ))}
        </ol>
      )}
      {more && (
        <button type="button" className="button small tl-more" onClick={onMore}>
          顯示更多（還有 {data.total_groups - Math.min(shown, data.groups.length)} 組）
        </button>
      )}
      <CrowdLine data={data} />
      <ul className="tl-notes note">
        {data.notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </>
  );
}

/** The 公告與報導時間軸 block of a stock page; renders nothing when the API predates it. */
export function StockTimelineCard({ symbol, asOf }: { symbol: string; asOf: string | null }) {
  const [scope, setScope] = useState<TimelineScope>("official");
  const [limit, setLimit] = useState(FIRST_PAGE);
  const [shown, setShown] = useState(COLLAPSED_GROUPS);
  const resource = useStockTimeline(symbol, asOf, scope, limit);
  const answer = resource.stale ? null : resource.data;
  if (answer && !answer.available) return null;
  const data = answer && answer.available ? answer.data : null;

  const onMore = () => {
    if (!data) return;
    const step = moreStep(data.groups.length, data.total_groups, shown);
    if (!step) return;
    setShown(shown + step.more);
    if (step.needsFetch) setLimit(MAX_PAGE);
  };
  const changeScope = (next: TimelineScope) => {
    setScope(next);
    setShown(COLLAPSED_GROUPS);
    setLimit(FIRST_PAGE);
  };

  return (
    <Card
      title="公告與報導時間軸"
      sub={`近 ${TIMELINE_DAYS} 天：公司公告和媒體報導的先後，以及公告前後的股價。`}
      aside={<SegmentedControl label="時間軸範圍" value={scope} options={SCOPES} onChange={changeScope} />}
      className={`tl-card${resource.stale || (resource.loading && data) ? " is-refreshing" : ""}`}
      id="timeline"
    >
      {data ? (
        <TimelineBody data={data} shown={shown} onMore={onMore} />
      ) : resource.error ? (
        <p className="today-error note" role="alert">
          <span>{resource.error.message}</span>
          <button type="button" className="button small" onClick={resource.reload}>
            重試
          </button>
        </p>
      ) : (
        <div className="sent-skeleton" role="status" aria-busy="true" aria-label="載入公告與報導時間軸">
          <span className="skeleton line" style={{ width: "70%" }} />
          <span className="skeleton block" style={{ height: "5rem" }} />
          <span className="skeleton line" style={{ width: "55%" }} />
        </div>
      )}
    </Card>
  );
}
