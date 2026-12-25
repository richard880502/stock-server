"use client";

import type { AccountSummary } from "@/lib/api/paper";
import { getPlaybookPaper } from "@/lib/api/playbook-paper";
import { usePolled } from "./use-paper-data";

/** Used until the server answers (or if it does not): the default of the sizing setting. */
const DEFAULT_SLOT_PCT = 2.25;

const MODE_NOTE = {
  rule: "大盤規則叫你等的訊號不買。",
  ignore_gate: "大盤規則叫你等的訊號也照買，用來對照。",
};

/** What a 規則追蹤 account is, shown once above it. */
export function ReadOnlyBanner({ account }: { account: AccountSummary }) {
  const paper = usePolled("playbook-paper", (signal) => getPlaybookPaper({ signal }));
  const slot = paper.data?.slot_pct ?? DEFAULT_SLOT_PCT;
  const follow = account.follow;
  return (
    <div className="notice" role="note" aria-label="規則追蹤帳戶">
      <div className="notice-body">
        <p>
          <strong>規則追蹤帳戶（唯讀）</strong>：站上規則的訊號自動下單，沒有人手動操作。
        </p>
        {follow && (
          <p>
            模式：{follow.label}。{MODE_NOTE[follow.mode]}
          </p>
        )}
        <p>
          每筆投入當時淨值的 {slot}%，現金不夠就跳過。在下一個交易日開盤附近買賣；「進出場」的成績頁記的是收盤價，兩邊的數字會有差。
        </p>
      </div>
    </div>
  );
}
