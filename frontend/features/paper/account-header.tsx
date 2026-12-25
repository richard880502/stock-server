"use client";

import type { AccountDetail, AccountSummary } from "@/lib/api/paper";
import { type SettingsFocus } from "./account-forms";
import {
  discountLabel,
  formatClock,
  formatMoney,
  formatSignedMoney,
  formatSignedPercent,
  ownAccounts,
  siteAccounts,
  toneClass,
} from "./paper-math";
import { Figure, type MenuHeading, type MenuItem, PaperMenu, SimBadge } from "./paper-ui";

/** Tooltip on the return figures: deposits and withdrawals do not move them. */
export const RETURN_TITLE = "時間加權報酬：入金不算獲利、出金不算虧損";

export type AccountActions = {
  onSelect: (id: string) => void;
  onNew: () => void;
  onSettings: (focus: SettingsFocus) => void;
  onReset: () => void;
  onArchive: () => void;
  onTransfer: () => void;
};

export const SITE_HEADING = "規則追蹤（唯讀）";

/** The switcher: the user's own accounts, then the site's under their divider, then 新增帳戶. */
export function accountMenuItems(
  accounts: AccountSummary[],
  selectedId: string,
  maxAccounts: number,
  actions: Pick<AccountActions, "onSelect" | "onNew">,
): (MenuItem | MenuHeading | "separator")[] {
  const own = ownAccounts(accounts);
  const site = siteAccounts(accounts);
  const canAdd = own.length < maxAccounts;
  const entry = (item: AccountSummary): MenuItem => ({
    key: item.id,
    // Under the 規則追蹤 heading the mode alone tells the two apart; the full name wraps.
    label: item.follow?.label ?? item.name,
    note: formatMoney(item.equity),
    selected: item.id === selectedId,
    onSelect: () => actions.onSelect(item.id),
  });
  return [
    ...own.map(entry),
    ...(site.length ? ["separator" as const, { key: "site", heading: SITE_HEADING }, ...site.map(entry)] : []),
    "separator",
    {
      key: "new",
      label: canAdd ? "新增帳戶" : `新增帳戶（已達 ${maxAccounts} 個上限）`,
      onSelect: canAdd ? actions.onNew : () => {},
    },
  ];
}

/** Header strip: account switcher, 「模擬」 badge, and the four figures that matter. */
export function AccountHeader({
  accounts,
  maxAccounts,
  account,
  detail,
  stale,
  actions,
}: {
  accounts: AccountSummary[];
  maxAccounts: number;
  account: AccountSummary;
  detail: AccountDetail | null;
  /** Figures belong to another account / are refetching: dim them. */
  stale: boolean;
  actions: AccountActions;
}) {
  const figures = detail ?? account;
  const capital = figures.contributed_capital;
  const showCapital = capital != null && capital !== figures.initial_cash;
  return (
    <header className="paper-header card" aria-label="模擬帳戶">
      <div className="paper-header-top">
        <h1 className="paper-title">模擬交易</h1>
        <SimBadge />
        <PaperMenu
          className="paper-account-switch"
          label={`切換帳戶，目前 ${account.name}`}
          trigger={<span className="paper-account-name">{account.name}</span>}
          items={accountMenuItems(accounts, account.id, maxAccounts, actions)}
        />
        {!account.read_only && (
          <PaperMenu
            className="paper-account-menu"
            align="end"
            label="帳戶選項"
            trigger={<span>帳戶選項</span>}
            items={[
              { key: "transfer", label: "入金／出金", onSelect: actions.onTransfer },
              "separator",
              { key: "rename", label: "改名", onSelect: () => actions.onSettings("name") },
              {
                key: "discount",
                label: "手續費折扣",
                note: discountLabel(account.commission_discount),
                onSelect: () => actions.onSettings("discount"),
              },
              {
                key: "daytrade",
                label: "允許現股當沖",
                note: account.allow_day_trade ? "開" : "關",
                onSelect: () => actions.onSettings("daytrade"),
              },
              "separator",
              { key: "reset", label: "重設帳戶…", danger: true, onSelect: actions.onReset },
              { key: "archive", label: "封存帳戶…", danger: true, onSelect: actions.onArchive },
            ]}
          />
        )}
        <p className="paper-asof num" aria-live="polite">
          價格時間 {formatClock(figures.prices_as_of)}
        </p>
      </div>
      <dl className={`paper-figures${stale ? " is-refreshing" : ""}`}>
        <Figure label="總權益">{formatMoney(figures.equity)}</Figure>
        {showCapital && (
          <Figure label="投入資金" className="text-muted">
            {formatMoney(capital)}
          </Figure>
        )}
        <Figure
          label="今日損益"
          className={toneClass(figures.day_pnl)}
          sub={formatSignedPercent(figures.day_return_pct)}
          subTitle={RETURN_TITLE}
        >
          {formatSignedMoney(figures.day_pnl)}
        </Figure>
        <Figure
          label="累計損益"
          className={toneClass(figures.total_pnl)}
          sub={formatSignedPercent(figures.total_return_pct)}
          subTitle={RETURN_TITLE}
        >
          {formatSignedMoney(figures.total_pnl)}
        </Figure>
        <Figure label="可用資金">{formatMoney(figures.available_cash)}</Figure>
        {figures.dividend_income != null && figures.dividend_income > 0 && (
          <Figure label="累計股利" className={toneClass(figures.dividend_income)}>
            {formatSignedMoney(figures.dividend_income)}
          </Figure>
        )}
      </dl>
    </header>
  );
}

export function AccountHeaderSkeleton() {
  return (
    <div className="paper-header card" aria-busy="true" aria-label="正在載入模擬帳戶">
      <div className="paper-header-top">
        <h1 className="paper-title">模擬交易</h1>
        <SimBadge />
      </div>
      <div className="paper-figures">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="paper-figure">
            <span className="skeleton line" style={{ width: "40%" }} />
            <span className="skeleton line" style={{ width: "70%", height: "1.5rem", marginTop: "0.4rem" }} />
          </div>
        ))}
      </div>
    </div>
  );
}
