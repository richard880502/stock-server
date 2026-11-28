"use client";

import { Card } from "@/components/card";
import { usePolled } from "@/features/paper/use-paper-data";
import { getMarketInternational, type InternationalLinkage } from "@/lib/api/international";
import { HeadlineList } from "./market-cards";
import { internationalFootnote, internationalHeadlines } from "./today-model";
import { CardError, CardSkeleton } from "./today-parts";

const REFRESH_MS = 10 * 60_000;

export function InternationalBody({ data }: { data: InternationalLinkage }) {
  const footnote = internationalFootnote(data);
  if ((data.series?.length ?? 0) === 0) {
    return (
      <>
        <p className="note">國際盤勢資料尚未就緒，台北清晨起陸續更新。</p>
        {footnote && <p className="today-meta">{footnote}</p>}
      </>
    );
  }
  return (
    <>
      <HeadlineList items={internationalHeadlines(data)} />
      {footnote && <p className="today-meta">{footnote}</p>}
    </>
  );
}

/** 國際盤勢: the overnight numbers that move Taiwan's open, each with its own data date. */
export function InternationalCard() {
  const resource = usePolled("today-international", (signal) => getMarketInternational(null, { signal }), REFRESH_MS);
  const data = resource.data;
  return (
    <Card
      title="國際盤勢"
      sub="期交所夜盤（清晨 5 點收盤）、前一美股交易日收盤與匯率；各列標明所屬日期"
      className="today-card today-intl"
    >
      {resource.error ? (
        <CardError message={resource.error.message} onRetry={resource.reload} />
      ) : !data ? (
        <CardSkeleton label="國際盤勢載入中" lines={5} />
      ) : (
        <InternationalBody data={data} />
      )}
    </Card>
  );
}
