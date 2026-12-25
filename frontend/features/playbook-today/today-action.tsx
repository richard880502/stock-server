"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { Card } from "@/components/card";
import { OddsLine } from "@/features/playbook/odds-line";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { getPlaybookToday, type PlaybookToday } from "@/lib/api/playbook";
import { shortDate } from "@/lib/format";
import { ListChanges } from "./list-changes";
import { MarketLine } from "./market-line";
import { MyStocks } from "./my-stocks";
import { PaperLine } from "./paper-line";
import "./today-action.css";

function Shell({ aside, children }: { aside?: ReactNode; children: ReactNode }) {
  return (
    <Card title="今日行動" aside={aside} className="today-card ta">
      {children}
    </Card>
  );
}

/** Block 4: the live record, always followed by the historical odds of each list. */
function Record({ today, paper }: { today: PlaybookToday; paper: ReactNode }) {
  return (
    <section className="ta-block" aria-label="成績">
      <h3>成績</h3>
      <p>{today.record_line?.text ?? "上線後的成績還沒開始累積。"}</p>
      {today.lists.map((list) => (
        <div key={list.setup} className="ta-odds">
          <p className="note">{list.label}的歷史成績</p>
          <OddsLine
            odds={list.odds}
            state={list.odds_state}
            statsChecked={today.rulebook?.stats_checked ?? false}
            variant="short"
          />
        </div>
      ))}
      <Link href="/playbook?tab=record" className="today-more">
        看每一筆紀錄 →
      </Link>
      {paper}
    </section>
  );
}

/** 今日行動 (spec 1.1): market rule, held stocks, this week's list, record. */
export function TodayActionView({
  today,
  holdings = <MyStocks />,
  paper = <PaperLine />,
}: {
  today: PlaybookToday;
  holdings?: ReactNode;
  paper?: ReactNode;
}) {
  const { market } = today;
  const note =
    today.data_note ??
    (today.data_complete || !today.as_of ? null : `資料還沒齊，以下是 ${shortDate(today.as_of)} 的結論。`);
  return (
    <Shell aside={today.as_of && <span className="today-meta">依 {shortDate(today.as_of)} 收盤</span>}>
      {note && <p className="note">{note}</p>}
      {market && <MarketLine market={market} />}
      {holdings}
      {market && today.lists.length > 0 && (
        <ListChanges
          lists={today.lists}
          dropped={today.dropped}
          exposure={market.exposure}
          reviewDate={today.review_date}
          refreshText={today.refresh_text}
        />
      )}
      {today.as_of && <Record today={today} paper={paper} />}
      <p className="note ta-disclaimer">{today.disclaimer}</p>
    </Shell>
  );
}

const loadToday = (_key: string, signal: AbortSignal) => getPlaybookToday({ signal });

/** Loads on its own; a failure stays inside this card. */
export function TodayAction() {
  const { data, error, reload } = usePlaybookResource("today", loadToday);
  if (data) return <TodayActionView today={data} />;
  return (
    <Shell>
      {error ? <CardError message={error.message} onRetry={reload} /> : <CardSkeleton label="今日行動載入中" lines={5} />}
    </Shell>
  );
}
