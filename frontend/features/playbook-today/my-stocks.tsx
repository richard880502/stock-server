"use client";

import Link from "next/link";
import { CardError, CardSkeleton } from "@/features/today/today-parts";
import { HOLDING_NEEDS_LOGIN } from "@/features/playbook/holding-form";
import { HoldingTag } from "@/features/playbook/status-tag";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import { type HoldingItem, type HoldingState, listPlaybookHoldings } from "@/lib/api/playbook";
import { useSession } from "@/lib/api/session";
import { stockHref } from "@/lib/stock-routes";

export const NOTHING_MARKED = "標記你持有哪幾檔，這裡就會提醒出場。";

const EXIT_HOW = "規則的做法是條件成立後的下一個交易日收盤賣出。";

/** Holdings with something to do; "hold" is not listed. */
const URGENCY: Partial<Record<HoldingState, number>> = { exit: 0, watch: 1 };

const actionText = ({ holding }: HoldingItem) => {
  if (!holding) return "";
  if (holding.status === "watch") return `留意：${holding.headline}`;
  // The headline names every condition with the date it began: one from weeks ago is not news.
  return `規則條件：出場。${holding.headline}。${EXIT_HOW}`;
};

export function HoldingsList({ items }: { items: HoldingItem[] }) {
  if (items.length === 0) return <p className="note">{NOTHING_MARKED}</p>;
  const actions = items
    .filter((item) => item.holding && URGENCY[item.holding.status] !== undefined)
    .sort((a, b) => URGENCY[a.holding!.status]! - URGENCY[b.holding!.status]!);
  const unknown = items.filter((item) => !item.holding).length;
  return (
    <>
      {actions.length > 0 && (
        <ul className="ta-rows">
          {actions.map((item) => (
            <li key={item.symbol}>
              <HoldingTag status={item.holding!.status} />{" "}
              <Link href={stockHref(item.symbol)} className="ta-name">
                {item.name} <span className="mono">{item.symbol.replace(/\.TWO?$/, "")}</span>
              </Link>
              <p>{actionText(item)}</p>
            </li>
          ))}
        </ul>
      )}
      {actions.length === 0 && unknown < items.length && <p>你的 {items.length - unknown} 檔今天都沒有訊號。</p>}
      {unknown > 0 && <p className="note">有 {unknown} 檔目前無法判斷。</p>}
    </>
  );
}

const loadHoldings = (_key: string, signal: AbortSignal) => listPlaybookHoldings({ signal });

function SignedInHoldings({ userId }: { userId: string }) {
  const { data, error, reload } = usePlaybookResource(userId, loadHoldings);
  if (data) return <HoldingsList items={data.items} />;
  // 403: signed in, but not with Google, which is where holdings are stored.
  if (error?.status === 403) return <p className="note">{HOLDING_NEEDS_LOGIN}</p>;
  if (error) return <CardError message={error.message} onRetry={reload} />;
  return <CardSkeleton label="持股訊號載入中" lines={2} />;
}

/** Block 2: the signals on the stocks the user marked as held. */
export function MyStocks() {
  const { user } = useSession();
  return (
    <section className="ta-block" aria-label="我的股票">
      <h3>我的股票</h3>
      {user ? <SignedInHoldings userId={user.id} /> : <p className="note">{HOLDING_NEEDS_LOGIN}</p>}
    </section>
  );
}
