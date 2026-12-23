"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Card } from "@/components/card";
import { EmptyState } from "@/components/empty-state";
import { InfoIcon } from "@/components/icons";
import { SegmentedControl, type SegmentOption } from "@/components/segmented-control";
import { KIND_LABEL } from "@/features/ai-review/format";
import { RecordDetail, RecordsTable } from "@/features/ai-review/records";
import { GroupTable, LegacyNote, ScoreSummary } from "@/features/ai-review/scorecard";
import { useReviewResource } from "@/features/ai-review/use-review-resource";
import {
  getReviewRecord,
  getReviewRecords,
  getReviewSummary,
  REVIEW_HORIZONS,
  type AdviceKind,
  type ReviewHorizon,
} from "@/lib/api/ai-review";

/** Records asked for per request; "載入更多" adds one more page. */
const PAGE_SIZE = 50;
/** How far back the scorecard looks. */
const SUMMARY_DAYS = 180;

const KINDS: AdviceKind[] = ["guide", "debate", "proposal"];

const HORIZON_OPTIONS: SegmentOption<ReviewHorizon>[] = REVIEW_HORIZONS.map((n) => ({
  value: n,
  label: `${n}日`,
}));

const KIND_OPTIONS: SegmentOption<string>[] = [
  { value: "all", label: "全部" },
  ...KINDS.map((kind) => ({ value: kind, label: KIND_LABEL[kind] })),
];

/** Placeholder rows while the scorecard or the record list is still empty. */
function LoadingRows() {
  return (
    <div aria-hidden="true" className="board-skeleton">
      <span className="skeleton block" style={{ height: 40 }} />
      <span className="skeleton block" style={{ height: 40 }} />
      <span className="skeleton block" style={{ height: 40 }} />
    </div>
  );
}

export function AiReviewPage() {
  const [horizon, setHorizon] = useState<ReviewHorizon>(5);
  const [kind, setKind] = useState<AdviceKind | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE_SIZE);

  const summary = useReviewResource(`summary|${horizon}|${kind}`, (signal) =>
    getReviewSummary({ horizon, days: SUMMARY_DAYS, kind }, { signal }),
  );
  const records = useReviewResource(`records|${kind}|${limit}`, (signal) =>
    getReviewRecords({ kind, limit, offset: 0 }, { signal }),
  );
  const detail = useReviewResource(
    selected ? `detail|${selected}` : null,
    (signal) => (selected === null ? Promise.resolve(null) : getReviewRecord(selected, { signal })),
  );

  // Bring the detail panel into view when a record is picked.
  useEffect(() => {
    if (selected === null) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    document
      .getElementById("air-detail")
      ?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }, [selected]);

  const items = records.data?.items ?? [];
  const canLoadMore = records.data !== null && records.data.total > items.length;
  const summaryData = summary.data;
  const recordsData = records.data;

  let summaryBody: ReactNode;
  if (summaryData === null && summary.error === null) {
    summaryBody = <LoadingRows />;
  } else if (summaryData === null) {
    summaryBody = (
      <EmptyState
        icon={<InfoIcon size={22} />}
        title="暫時無法載入成績"
        action={
          <button type="button" className="button small" onClick={summary.retry}>
            重試
          </button>
        }
      >
        {summary.error}
      </EmptyState>
    );
  } else {
    summaryBody = (
      <>
        <ScoreSummary summary={summaryData} />
        <div className="air-groups">
          <GroupTable field="kind" groups={summaryData.by_kind} />
          <GroupTable field="prompt_version" groups={summaryData.by_prompt_version} />
          <GroupTable field="regime" groups={summaryData.by_regime} />
          <GroupTable field="stance" groups={summaryData.by_stance} />
        </div>
      </>
    );
  }

  let recordsBody: ReactNode;
  if (recordsData === null && records.error === null) {
    recordsBody = <LoadingRows />;
  } else if (recordsData === null) {
    recordsBody = (
      <EmptyState
        icon={<InfoIcon size={22} />}
        title="暫時無法載入建議記錄"
        action={
          <button type="button" className="button small" onClick={records.retry}>
            重試
          </button>
        }
      >
        {records.error}
      </EmptyState>
    );
  } else {
    recordsBody = (
      <RecordsTable
        records={items}
        horizon={horizon}
        selectedId={selected}
        onSelect={(id) => setSelected((current) => (current === id ? null : id))}
      />
    );
  }

  return (
    <section className="air-page">
      <div className="view-heading">
        <h1>AI 成績單</h1>
        <p>回頭看 AI 給過的建議準不準：建議當下的立場，對照之後 5、20、60 個交易日的實際走勢。</p>
        <LegacyNote />
      </div>

      <div className="air-controls">
        <SegmentedControl
          label="評分期間"
          value={horizon}
          options={HORIZON_OPTIONS}
          onChange={setHorizon}
        />
        <SegmentedControl
          label="建議類型"
          value={kind ?? "all"}
          options={KIND_OPTIONS}
          onChange={(value) => setKind(value === "all" ? null : (value as AdviceKind))}
          wrap
        />
      </div>

      <div className={`air-summary${summary.stale || summary.loading ? " is-refreshing" : ""}`}>
        {summaryBody}
      </div>

      <p className="note air-method">
        方向正確的算法：偏多的建議之後上漲、偏空或謹慎的建議之後下跌，就算正確；中性不計入命中率。報酬從建議當天的收盤價起算（非交易日給的建議用前一個交易日），已加回期間內的現金股利；遇到除權、增資或價格不連續的樣本不列入。同一檔股票同一天重複產生的建議只算最新一筆。這是事後統計，不代表未來表現。
      </p>

      <Card title="建議記錄">
        <p className="note air-privacy">AI 判讀與多空辯論不含個人資料，所有登入的使用者都看得到；交易提案只有本人看得到。</p>
        {recordsBody}
        {canLoadMore && (
          <div className="air-more">
            <button type="button" className="button small" onClick={() => setLimit((n) => n + PAGE_SIZE)}>
              載入更多
            </button>
          </div>
        )}
      </Card>

      {selected !== null && (
        <div id="air-detail">
          <RecordDetail
            record={detail.stale ? null : detail.data}
            loading={detail.loading}
            error={detail.error}
            onClose={() => setSelected(null)}
          />
        </div>
      )}
    </section>
  );
}
