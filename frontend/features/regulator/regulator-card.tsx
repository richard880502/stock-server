"use client";

import { Card } from "@/components/card";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { safeUrl, type LayerView } from "@/features/sentiment/sentiment-model";
import type { Layer } from "@/features/sentiment/use-sentiment";
import type { RegulatorDailyCounts, RegulatorNotice, RegulatorNoticePage } from "@/lib/api/regulator";
import { coverageNote, countsLine, kindLabel, SECTION_SUB, shortDate } from "./regulator-model";
import { HOME_ITEMS, useMarketRegulator } from "./use-regulator";

/** One notice: a kind badge, the title as a link to the original, the date the FSC gave. */
export function NoticeRow({ item }: { item: RegulatorNotice }) {
  const href = safeUrl(item.url);
  const label = kindLabel(item.kind, item.kind_label);
  const title = item.title.trim() || "（無標題）";
  return (
    <li className="reg-row">
      <span className={`chip plain reg-kind reg-kind-${item.kind}`}>{label}</span>
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`${label}：${title}（另開新視窗，金管會網站）`}>
          {title}
        </a>
      ) : (
        <span>{title}</span>
      )}
      <span className="reg-date mono">{shortDate(item.published_on)}</span>
    </li>
  );
}

export function NoticeList({ items }: { items: RegulatorNotice[] }) {
  return (
    <ul className="reg-list" aria-label="主管機關公告">
      {items.map((item) => (
        <NoticeRow key={item.id} item={item} />
      ))}
    </ul>
  );
}

function Body({ page, daily }: { page: RegulatorNoticePage; daily: RegulatorDailyCounts | null }) {
  const counts = countsLine(daily);
  const items = page.items.slice(0, HOME_ITEMS);
  const note = items.length === 0 ? (page.notice ?? "目前沒有收錄到公告。") : coverageNote(page.coverage_from);
  return (
    <>
      {counts && <p className="reg-counts">{counts}</p>}
      {items.length > 0 && <NoticeList items={items} />}
      {note && <p className="today-meta">{note}</p>}
    </>
  );
}

export function RegulatorCardView({ notices, daily }: { notices: Layer<RegulatorNoticePage>; daily: Layer<RegulatorDailyCounts> }) {
  const view: LayerView<RegulatorNoticePage> = notices.view;
  if (view.phase === "unavailable") return null;
  const counts = daily.view.phase === "ready" ? daily.view.data : null;
  return (
    <Card title="主管機關公告" sub={SECTION_SUB} className="today-card reg-card">
      {view.phase === "loading" ? (
        <CardSkeleton label="主管機關公告載入中" lines={4} />
      ) : view.phase === "error" ? (
        <CardError message={view.message} onRetry={notices.reload} />
      ) : (
        <Body page={view.data} daily={counts} />
      )}
    </Card>
  );
}

export function RegulatorCard() {
  const { notices, daily } = useMarketRegulator();
  return <RegulatorCardView notices={notices} daily={daily} />;
}
