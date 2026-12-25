"use client";

import Link from "next/link";
import { Stat, StatGrid } from "@/components/stat";
import { formatMoney, formatPercent, formatSignedPercent, toneClass } from "@/features/paper/paper-math";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import { getPlaybookPaper, type PlaybookPaper, type PlaybookPaperAccount } from "@/lib/api/playbook-paper";
import { shortDate } from "@/lib/format";

/** The anchor the home card links to. */
export const PAPER_RECORD_ID = "paper-record";

export const PAPER_OFF = "模擬帳戶實績目前沒有啟用。";
export const PAPER_NOT_YET = "模擬帳戶還沒建立，系統第一次自動執行後才會出現。";

const SKIP_LABEL: Record<string, string> = {
  duplicate: "同一檔已經持有",
  no_price: "沒有價格",
  price_above_slot: "一股就超過單筆金額",
  no_cash: "現金不足",
};

export function skippedText(skipped: Record<string, number>): string {
  const parts = Object.entries(skipped)
    .filter(([, count]) => count > 0)
    .map(([reason, count]) => `${SKIP_LABEL[reason] ?? reason} ${count} 筆`);
  return parts.length ? `跳過的訊號：${parts.join("、")}` : "沒有跳過任何訊號";
}

const signed = (value: number | null) => (value === null ? "—" : formatSignedPercent(value));

function AccountCard({ account }: { account: PlaybookPaperAccount }) {
  return (
    <section className="pbp-column" aria-label={account.label}>
      <h3>{account.label}</h3>
      <p className="note num">自 {shortDate(account.started_at.slice(0, 10))} 起</p>
      <StatGrid>
        <Stat label="淨值" value={formatMoney(account.equity)} />
        <Stat
          label="報酬"
          value={signed(account.total_return_pct)}
          valueClassName={toneClass(account.total_return_pct)}
          note={`同期加權指數 ${signed(account.benchmark_return_pct)}`}
        />
        <Stat label="持股" value={`${account.positions} 檔`} />
        <Stat label="現金比例" value={formatPercent(account.cash_pct)} />
        <Stat
          label="已成交"
          value={`買 ${account.buys_filled}／賣 ${account.sells_filled}`}
          note={account.working_orders > 0 ? `筆，另有 ${account.working_orders} 筆委託中` : "筆"}
        />
      </StatGrid>
      <p className="note num">{skippedText(account.skipped)}</p>
      <Link href={`/paper?account=${encodeURIComponent(account.id)}`} className="button small">
        看明細
      </Link>
    </section>
  );
}

/** 模擬帳戶實績: what a site account following the rules actually made. */
export function PaperRecordView({ data }: { data: PlaybookPaper }) {
  if (!data.enabled || data.accounts.length === 0) {
    return <p className="note">{data.enabled ? PAPER_NOT_YET : PAPER_OFF}</p>;
  }
  return (
    <>
      <div className="pbp-compare">
        {data.accounts.map((account) => (
          <AccountCard key={account.id} account={account} />
        ))}
      </div>
      {data.notes.length > 0 && (
        <ul className="note" aria-label="計算方式">
          {data.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </>
  );
}

const loadPaper = (_key: string, signal: AbortSignal) => getPlaybookPaper({ signal });

/** Loads on its own: a failure here leaves the ledger below it usable. */
export function PaperRecord() {
  const { data, error, reload } = usePlaybookResource("paper", loadPaper);
  return (
    <section id={PAPER_RECORD_ID} className="card pbp-card" aria-label="模擬帳戶實績">
      <h2 className="card-title">模擬帳戶實績</h2>
      {data ? (
        <PaperRecordView data={data} />
      ) : error ? (
        <p className="note" role="status">
          暫時無法載入模擬帳戶實績。{" "}
          <button type="button" className="button small" onClick={reload}>
            重試
          </button>
        </p>
      ) : (
        <span className="skeleton line" style={{ width: "60%" }} aria-busy="true" aria-label="載入模擬帳戶實績" />
      )}
    </section>
  );
}
