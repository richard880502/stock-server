"use client";

import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { InfoIcon } from "@/components/icons";
import { closuresText } from "./format";
import { HealthGrid, Legend } from "./grid";
import { ProblemList } from "./problems";
import { SourceTable } from "./sources";
import { useHealthReport } from "./use-health";

/** Days shown as columns. */
const WINDOW_DAYS = 30;

export function DataHealthPage() {
  const report = useHealthReport(WINDOW_DAYS);

  return (
    <section className="dh-page">
      <div className="view-heading">
        <h1>資料健康狀態</h1>
        <p>每種資料每天有沒有收進來、哪裡漏了、各外部來源今天被請求了幾次。資料沒收到時，這裡會比你先發現。</p>
      </div>

      {report.data === null ? (
        report.error === null ? (
          <div aria-hidden="true" className="board-skeleton">
            <span className="skeleton block" style={{ height: 72 }} />
            <span className="skeleton block" style={{ height: 320 }} />
          </div>
        ) : (
          <EmptyState
            icon={<InfoIcon size={22} />}
            title="暫時無法載入資料健康狀態"
            action={
              <button type="button" className="button small" onClick={report.retry}>
                重試
              </button>
            }
          >
            {report.error}
          </EmptyState>
        )
      ) : (
        <>
          <ProblemList report={report.data} />
          <Card
            title="每日收錄狀態"
            sub={`最近 ${report.data.days.length} 天；假日與還沒到公布時間的日子不算漏。`}
          >
            <Legend />
            {report.data.inferred_closures.length > 0 && (
              <p className="note dh-closures">{closuresText(report.data.inferred_closures)}</p>
            )}
            <HealthGrid datasets={report.data.datasets} days={report.data.days} />
            <p className="note dh-method">
              「已收齊」是筆數達到近期正常水準的六成以上；「只收到一部分」是遠少於平常。每月營收與季報看法定申報期限，每週的集保戶股權分散表看週五的資料（週末才公布）。遇到颱風等臨時休市，兩個交易所都回報沒有資料的日子也不算漏。
            </p>
          </Card>
          <Card title="外部來源的請求量" sub="每個來源今天用了多少、有沒有被擋。">
            <SourceTable sources={report.data.sources} />
          </Card>
        </>
      )}
    </section>
  );
}
