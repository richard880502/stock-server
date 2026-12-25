"use client";

import Link from "next/link";
import { Card } from "@/components/card";
import { getHoldingsReview, type HoldingsReview, type ReviewAlert, type ReviewPosition } from "@/lib/api/paper-review";
import { stockHref } from "@/lib/stock-routes";
import { formatSignedMoney, formatSignedPercent, toneClass } from "./paper-math";
import { levelsText, SEVERITY_LABEL, shortDate, splitPositions } from "./review-math";
import { usePolled } from "./use-paper-data";
import "./holdings-review.css";

const code = (symbol: string) => symbol.replace(/\.TWO?$/, "");

function AlertLine({ alert }: { alert: ReviewAlert }) {
  return (
    <li className="review-alert">
      <span className="review-tag" data-severity={alert.severity}>
        {SEVERITY_LABEL[alert.severity] ?? alert.severity}
      </span>
      <Link href={alert.link || "#"} title="開啟個股頁">
        {alert.message}
      </Link>
    </li>
  );
}

export function ReviewItem({ position, showInfo = true }: { position: ReviewPosition; showInfo?: boolean }) {
  const alerts = showInfo ? position.alerts : position.alerts.filter((a) => a.severity !== "info");
  const levels = levelsText(position);
  return (
    <li className="review-item" data-severity={position.severity ?? "none"}>
      <div className="review-head">
        <Link href={stockHref(position.symbol)} className="review-stock" title="開啟個股頁">
          {position.name}
          <span className="review-code num">{code(position.symbol)}</span>
        </Link>
        <span className="review-money num">
          {position.close == null ? "無收盤價" : `收盤 ${position.close.toLocaleString("zh-TW")}`}
          {position.close != null && position.unrealized_pct != null && (
            <>
              {" · "}
              <span className={toneClass(position.unrealized_pnl)}>
                {formatSignedMoney(position.unrealized_pnl)}（{formatSignedPercent(position.unrealized_pct)}）
              </span>
            </>
          )}
        </span>
      </div>
      {levels && <p className="review-meta">{levels}</p>}
      {alerts.length > 0 && (
        <ul className="review-alerts">
          {alerts.map((alert, index) => (
            <AlertLine key={`${alert.kind}-${index}`} alert={alert} />
          ))}
        </ul>
      )}
    </li>
  );
}

/** The review as plain markup (no data fetching): easy to test and to reuse. */
export function ReviewView({ review }: { review: HoldingsReview }) {
  const { attention, rest } = splitPositions(review.positions);
  return (
    <>
      <p className="review-summary" role="status">
        {review.summary.text}
      </p>
      {attention.length > 0 && (
        <ul className="review-list">
          {attention.map((position) => (
            <ReviewItem key={position.symbol} position={position} />
          ))}
        </ul>
      )}
      {rest.length > 0 && (
        <details className="review-rest">
          <summary>
            {attention.length ? `另外 ${rest.length} 檔沒有要處理的事項` : `${rest.length} 檔持股的提醒資訊`}
          </summary>
          <ul className="review-rest-list">
            {rest.map((position) => (
              <ReviewItem key={position.symbol} position={position} />
            ))}
          </ul>
        </details>
      )}
      {review.notes.length > 0 && (
        <ul className="review-notes">
          {review.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * 持股檢視: which holdings need attention today and why, from stored data (no live quotes).
 * It only informs; nothing here sells or places an order. Hidden when the account holds nothing.
 */
export function HoldingsReviewBlock({
  accountId,
  refreshToken = 0,
  readOnly = false,
}: {
  accountId: string;
  refreshToken?: number;
  /** A site account trades by its rules, so "nothing is sold automatically" would be wrong. */
  readOnly?: boolean;
}) {
  const state = usePolled(`review|${accountId}|${refreshToken}`, (signal) => getHoldingsReview(accountId, { signal }));
  const review = state.data && state.data.account_id === accountId ? state.data : null;
  if (review && review.positions.length === 0) return null;
  return (
    <Card
      title="持股檢視"
      sub={
        review
          ? `依 ${shortDate(review.as_of)} 收盤資料；${readOnly ? "僅供參考，這個帳戶仍照站上規則買賣" : "只提醒，不會自動賣出"}`
          : "依最近一個交易日的收盤資料"
      }
      className={`paper-review${state.stale ? " is-refreshing" : ""}`}
    >
      {review ? (
        <ReviewView review={review} />
      ) : state.error ? (
        <p className="review-state" role="alert">
          暫時無法載入持股檢視。{" "}
          <button type="button" className="button small" onClick={state.reload}>
            重試
          </button>
        </p>
      ) : (
        <span className="skeleton block" style={{ height: "4rem" }} aria-busy="true" aria-label="載入持股檢視" />
      )}
    </Card>
  );
}

