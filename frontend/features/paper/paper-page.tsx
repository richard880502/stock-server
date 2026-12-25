"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Card } from "@/components/card";
import { ErrorBanner } from "@/components/error-banner";
import {
  archiveAccount,
  createAccount,
  getAccount,
  getEquity,
  getRules,
  listAccounts,
  type NewAccount,
  postTransfer,
  type AccountPatch,
  type OrderSide,
  type OrderUnit,
  type Position,
  resetAccount,
  type TransferBody,
  updateAccount,
} from "@/lib/api/paper";
import { parseProposalParam, PAPER_ACCOUNT_KEY, prefillFromProposal, STATUS_LABEL as PROPOSAL_STATUS } from "@/features/proposals/proposal-math";
import { ProposalsPanel } from "@/features/proposals/proposals-panel";
import { useProposalLookup } from "@/features/proposals/use-proposal-lookup";
import type { Proposal } from "@/lib/api/proposals";
import { useDashboard } from "@/lib/dashboard-context";
import { useLiveQuotes } from "@/lib/live-quotes";
import { readStorage, writeStorage } from "@/lib/safe-storage";
import { AccountSettingsForm, NewAccountForm, type SettingsFocus } from "./account-forms";
import { AccountHeader, AccountHeaderSkeleton } from "./account-header";
import { EquityCard } from "./equity-card";
import { HoldingsReviewBlock } from "./holdings-review";
import { refreshKey } from "./review-math";
import { OrderTicket, type TicketPrefill } from "./order-ticket";
import "@/features/proposals/proposals.css";
import { OrdersPanel } from "./orders-panel";
import {
  applyLivePrices,
  type EquityRange,
  maxSellLots,
  maxSellShares,
  oddLotEnabled,
  ownAccounts,
  parseDeepLink,
  RANGE_DAYS,
  ruleEmptyText,
  selectAccount,
  sellableOddShares,
} from "./paper-math";
import { PaperDialog, SIM_DISCLAIMER, SimBadge } from "./paper-ui";
import { PerformanceCard } from "./performance-card";
import { PositionsTable } from "./positions-table";
import { ReadOnlyBanner } from "./read-only-banner";
import { ResetAmountField, TransferForm } from "./transfer-forms";
import { parseInitialCash, resetInitialCash } from "./transfer-math";
import { usePolled } from "./use-paper-data";

const ACCOUNT_KEY = PAPER_ACCOUNT_KEY;
const NO_SYMBOLS: string[] = [];

type Dialog =
  | null
  | { kind: "new" }
  | { kind: "settings"; focus: SettingsFocus }
  | { kind: "reset"; step: 1 | 2; cashText: string }
  | { kind: "transfer" }
  | { kind: "archive" };

/** 模擬交易: header strip, equity curve, positions, orders, and the order ticket. */
export function PaperPage() {
  const search = useSearchParams();
  const router = useRouter();
  const { recentSymbols } = useDashboard();

  const accounts = usePolled("accounts", (signal) => listAccounts({ signal }));
  const rules = usePolled("rules", (signal) => getRules({ signal }));
  const [chosen, setChosen] = useState<string | null>(() => readStorage(ACCOUNT_KEY));
  const list = accounts.data?.accounts ?? [];
  // `?account=<id>` (the links from the 成績 tab) wins until another account is chosen.
  const linked = search.get("account");
  const account = selectAccount(list, linked, chosen);
  const accountId = account?.id ?? null;
  const readOnly = account?.read_only === true;
  const own = ownAccounts(list);
  // A linked account of the user's own is remembered like a chosen one; a site account never is.
  const linkedOwn = linked !== null && own.some((item) => item.id === linked) ? linked : null;
  useEffect(() => {
    if (linkedOwn) writeStorage(ACCOUNT_KEY, linkedOwn);
  }, [linkedOwn]);

  const detail = usePolled(accountId ? `detail|${accountId}` : null, (signal) => getAccount(accountId as string, { signal }), 10_000);
  const [range, setRange] = useState<EquityRange>("3m");
  const equity = usePolled(
    accountId ? `equity|${accountId}|${range}` : null,
    (signal) => getEquity(accountId as string, RANGE_DAYS[range], { signal }),
    60_000,
  );

  const [ticketSymbol, setTicketSymbol] = useState<string | null>(null);
  const [prefill, setPrefill] = useState<TicketPrefill | null>(() => {
    const link = parseDeepLink(search);
    return link.symbol ? { nonce: 1, symbol: link.symbol, side: link.side ?? "buy", lots: link.lots ?? undefined } : null;
  });
  const [sheetOpen, setSheetOpen] = useState(false);
  const [proposalsToken, setProposalsToken] = useState(0);
  const proposalParam = parseProposalParam(search);
  const appliedProposal = useRef<string | null>(null);
  const [ordersToken, setOrdersToken] = useState(0);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const detailData = detail.data && detail.data.id === accountId ? detail.data : null;
  const emptyText = account && readOnly ? ruleEmptyText(detailData ?? account) : undefined;
  // Refetch the review and performance cards when holdings or realised P&L change (also on a
  // fill made by the matching engine), not only when this page places or cancels an order.
  const insightsToken = refreshKey(detailData, ordersToken);
  const symbols = useMemo(() => {
    const set = new Set<string>(detailData?.positions.map((p) => p.symbol) ?? []);
    if (ticketSymbol) set.add(ticketSymbol);
    return set.size ? [...set] : NO_SYMBOLS;
  }, [detailData, ticketSymbol]);
  const { quotes } = useLiveQuotes(symbols);
  const live = useMemo(() => (detailData ? applyLivePrices(detailData, quotes) : null), [detailData, quotes]);

  const names = useMemo(() => {
    const map = new Map<string, string>();
    recentSymbols.forEach((item) => item.name && map.set(item.symbol, item.name));
    detailData?.positions.forEach((p) => map.set(p.symbol, p.name));
    return map;
  }, [recentSymbols, detailData]);

  const { reload: reloadAccounts } = accounts;
  const { reload: reloadDetail } = detail;
  const { reload: reloadEquity } = equity;
  const refreshMoney = useCallback(() => {
    reloadDetail();
    reloadAccounts();
    reloadEquity();
  }, [reloadDetail, reloadAccounts, reloadEquity]);
  const afterOrderChange = useCallback(() => {
    setOrdersToken((n) => n + 1);
    refreshMoney();
  }, [refreshMoney]);

  // Escape closes the phone order sheet.
  useEffect(() => {
    if (!sheetOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSheetOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [sheetOpen]);

  const choose = (id: string) => {
    setChosen(id);
    if (!list.some((item) => item.id === id && item.read_only)) writeStorage(ACCOUNT_KEY, id);
    if (linked) router.replace("/paper");
  };
  const fillFromProposal = useCallback((proposal: Proposal) => {
    const fill = prefillFromProposal(proposal);
    if (!fill) return;
    setPrefill((previous) => ({ nonce: (previous?.nonce ?? 0) + 1, ...fill }));
    setSheetOpen(true);
  }, []);

  // `?proposal=<id>`: switch to the account that owns it, then fill the ticket once.
  // Proposals belong to the user's own accounts only.
  const lookup = useProposalLookup(proposalParam, own.length ? own : null, readOnly ? null : accountId, (proposal) => {
    if (appliedProposal.current === proposal.id) return;
    appliedProposal.current = proposal.id;
    if (proposal.account_id && proposal.account_id !== accountId) choose(proposal.account_id);
    if (proposal.status === "pending") fillFromProposal(proposal);
  });

  const proposalNotice = (() => {
    if (!proposalParam || !lookup) return null;
    if (lookup.phase === "missing") return "找不到這份 AI 提案，可能已被刪除，或不屬於你的帳戶。";
    if (lookup.phase === "error") return "暫時無法讀取這份 AI 提案，請稍後再試。";
    if (lookup.phase !== "found") return null;
    const proposal = lookup.proposal;
    if (proposal.status !== "pending") {
      const label = typeof proposal.status === "string" ? PROPOSAL_STATUS[proposal.status as keyof typeof PROPOSAL_STATUS] : null;
      return `這份 AI 提案${label ? `狀態為「${label}」` : "已不是待確認狀態"}，不能再帶入委託。`;
    }
    return prefillFromProposal(proposal) ? null : "這份 AI 提案沒有可帶入的委託。";
  })();
  const clearProposalParam = () => {
    if (proposalParam) router.replace("/paper");
  };
  const closeDialog = () => {
    setDialog(null);
    setFormError(null);
  };

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setFormError(null);
    try {
      await action();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "操作失敗");
    } finally {
      setBusy(false);
    }
  };

  const create = (body: NewAccount) =>
    run(async () => {
      const created = await createAccount(body);
      choose(created.id);
      accounts.reload();
      closeDialog();
    });
  const patch = (changes: AccountPatch) =>
    run(async () => {
      if (!accountId) return;
      await updateAccount(accountId, changes);
      refreshMoney();
      closeDialog();
    });
  const reset = (initialCash?: number) =>
    run(async () => {
      if (!accountId) return;
      await resetAccount(accountId, initialCash);
      afterOrderChange();
      closeDialog();
    });
  const transfer = (body: TransferBody) =>
    run(async () => {
      if (!accountId) return;
      await postTransfer(accountId, body);
      afterOrderChange();
      closeDialog();
    });
  const archive = () =>
    run(async () => {
      if (!accountId) return;
      await archiveAccount(accountId);
      setChosen(null);
      writeStorage(ACCOUNT_KEY, null);
      accounts.reload();
      closeDialog();
    });

  const trade = (position: Position, side: OrderSide, unit: OrderUnit = "lot") => {
    const odd = side === "sell" && unit === "odd" && oddLotEnabled(rules.data);
    setPrefill((previous) => ({
      nonce: (previous?.nonce ?? 0) + 1,
      symbol: position.symbol,
      name: position.name,
      side,
      ...(odd
        ? { unit: "odd" as const, shares: Math.max(1, position.available_shares >= 1000 ? sellableOddShares(position) : maxSellShares(position)) }
        : { lots: side === "sell" ? Math.max(1, maxSellLots(position)) : 1 }),
    }));
    setSheetOpen(true);
  };

  /* ---- Page-level states ------------------------------------------------------------------ */

  if (accounts.error && !accounts.data) {
    if (accounts.error.status === 403) {
      return (
        <div className="paper-page">
          <Card className="paper-gate">
            <SimBadge />
            <h1>模擬交易需要以 Google 帳戶登入</h1>
            <p>使用 API 金鑰或密碼登入時無法使用模擬帳戶。請登出後改用 Google 帳戶登入。</p>
          </Card>
        </div>
      );
    }
    return (
      <div className="paper-page">
        <h1 className="paper-title">模擬交易</h1>
        <ErrorBanner message={accounts.error.message} onDismiss={() => {}} onRetry={accounts.reload} />
      </div>
    );
  }

  if (!accounts.data) {
    return (
      <div className="paper-page" aria-busy="true">
        <AccountHeaderSkeleton />
        <span className="skeleton block" style={{ height: "16rem" }} />
      </div>
    );
  }

  if (!account) {
    return (
      <div className="paper-page">
        <Card className="paper-first-run">
          <div className="paper-first-head">
            <h1>開始模擬交易</h1>
            <SimBadge />
          </div>
          <p>
            用虛擬資金，照著真實的即時行情練習買賣台股，看看你的想法實際會賺還是賠。
            {SIM_DISCLAIMER}，也不會動到你任何真實的錢。
          </p>
          <NewAccountForm onSubmit={create} busy={busy} error={formError} />
        </Card>
      </div>
    );
  }

  const openOrder = () => setSheetOpen(true);
  return (
    <div className="paper-page">
      <AccountHeader
        accounts={list}
        maxAccounts={accounts.data.max_accounts}
        account={account}
        detail={live}
        stale={detail.stale || (detail.loading && !live)}
        actions={{
          onSelect: choose,
          onNew: () => setDialog({ kind: "new" }),
          onSettings: (focus) => setDialog({ kind: "settings", focus }),
          onReset: () => setDialog({ kind: "reset", step: 1, cashText: String(account.initial_cash) }),
          onArchive: () => setDialog({ kind: "archive" }),
          onTransfer: () => setDialog({ kind: "transfer" }),
        }}
      />
      {readOnly && <ReadOnlyBanner account={account} />}
      {proposalNotice && (
        <div className="notice" role="status">
          <div className="notice-body">
            <p>{proposalNotice}</p>
          </div>
          <div className="notice-actions">
            <button type="button" className="button small" onClick={clearProposalParam}>
              關閉
            </button>
          </div>
        </div>
      )}
      {detail.error && !live && <ErrorBanner message={detail.error.message} onDismiss={() => {}} onRetry={detail.reload} />}

      <div className={`paper-layout${readOnly ? " read-only" : ""}`}>
        <div className="paper-main">
          <EquityCard
            points={equity.data}
            loading={equity.loading}
            stale={equity.stale}
            range={range}
            onRange={setRange}
            readOnly={readOnly}
          />
          {equity.error && !equity.data && (
            <ErrorBanner message={equity.error.message} onDismiss={() => {}} onRetry={equity.reload} />
          )}
          {accountId && <HoldingsReviewBlock accountId={accountId} refreshToken={insightsToken} readOnly={readOnly} />}
          <PositionsTable
            positions={live?.positions ?? null}
            loading={detail.loading}
            stale={detail.stale}
            onTrade={trade}
            oddEnabled={oddLotEnabled(rules.data)}
            readOnlyEmpty={emptyText}
          />
          {accountId && !readOnly && (
            <ProposalsPanel accountId={accountId} refreshToken={proposalsToken} onUse={fillFromProposal} />
          )}
          <OrdersPanel
            accountId={account.id}
            workingHint={live?.working_orders ?? account.working_orders}
            refreshToken={ordersToken}
            names={names}
            onWorkingChanged={refreshMoney}
            onCancelled={afterOrderChange}
            readOnlyEmpty={emptyText}
          />
          <PerformanceCard accountId={account.id} refreshToken={insightsToken} readOnly={readOnly} />
        </div>

        {!readOnly && (
          <>
            <aside
              className="paper-ticket-col"
              data-open={sheetOpen}
              aria-label="下單區"
            >
              <div className="paper-sheet-bar">
                <button type="button" className="button small" onClick={() => setSheetOpen(false)}>
                  收合
                </button>
              </div>
              <OrderTicket
                account={live ?? account}
                positions={live?.positions ?? []}
                rules={rules.data}
                rulesLoading={rules.loading}
                rulesError={rules.error?.message ?? null}
                prefill={prefill}
                quote={ticketSymbol ? quotes.get(ticketSymbol.toUpperCase()) : undefined}
                recents={recentSymbols}
                onSymbolChange={setTicketSymbol}
                onPlaced={afterOrderChange}
                onProposalSubmitted={(consumed) => {
                  setProposalsToken((n) => n + 1);
                  if (consumed) clearProposalParam();
                }}
                onViewProposal={() => setSheetOpen(false)}
              />
            </aside>
            {sheetOpen && <div className="paper-scrim" onClick={() => setSheetOpen(false)} aria-hidden="true" />}
          </>
        )}
      </div>

      {!readOnly && (
        <button type="button" className="button primary paper-fab" onClick={openOrder} aria-expanded={sheetOpen}>
          下單
        </button>
      )}

      <PaperDialog open={dialog?.kind === "new"} onClose={closeDialog} title="新增模擬帳戶">
        <NewAccountForm
          onSubmit={create}
          busy={busy}
          error={formError}
          submitLabel="建立帳戶"
        />
      </PaperDialog>

      {!readOnly && (
        <>
          <PaperDialog open={dialog?.kind === "settings"} onClose={closeDialog} title="帳戶設定">
            {dialog?.kind === "settings" && (
              <AccountSettingsForm
                account={account}
                focus={dialog.focus}
                busy={busy}
                error={formError}
                onSubmit={patch}
                onCancel={closeDialog}
              />
            )}
          </PaperDialog>

          <PaperDialog
            open={dialog?.kind === "reset"}
            onClose={closeDialog}
            title={dialog?.kind === "reset" && dialog.step === 2 ? "最後確認：重設帳戶" : "重設帳戶"}
          >
            {dialog?.kind === "reset" && (
              <div className="paper-form">
                {dialog.step === 1 ? (
                  <>
                    <p>重設「{account.name}」會：</p>
                    <ul className="paper-rule-list">
                      <li>取消所有委託中的單</li>
                      <li>清除目前持股，並把現金換成下方的初始資金（過去的入金與出金不再計入）</li>
                      <li>權益曲線與損益從頭開始計算；舊的成交紀錄會封存，不再計入績效</li>
                    </ul>
                    <ResetAmountField
                      value={dialog.cashText}
                      current={account.initial_cash}
                      onChange={(cashText) => setDialog({ ...dialog, cashText })}
                    />
                    <div className="paper-actions">
                      <button type="button" className="button" onClick={closeDialog}>取消</button>
                      <button
                        type="button"
                        className="button danger"
                        disabled={parseInitialCash(dialog.cashText) === null}
                        onClick={() => setDialog({ ...dialog, step: 2 })}
                      >
                        我了解，繼續
                      </button>
                    </div>
                  </>
                ) : (
                  <>
                    <p>
                      這個動作無法復原。確定要重設「{account.name}」並以 NT${" "}
                      {(parseInitialCash(dialog.cashText) ?? account.initial_cash).toLocaleString("zh-TW")}{" "}
                      作為新的初始資金嗎？{SIM_DISCLAIMER}，重設只影響模擬資料。
                    </p>
                    {formError && <p className="inline-error" role="alert">{formError}</p>}
                    <div className="paper-actions">
                      <button type="button" className="button" onClick={closeDialog} disabled={busy}>取消</button>
                      <button
                        type="button"
                        className="button danger"
                        onClick={() => reset(resetInitialCash(dialog.cashText, account.initial_cash))}
                        disabled={busy}
                        autoFocus
                      >
                        {busy ? "重設中…" : "確認重設"}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}
          </PaperDialog>

          <PaperDialog open={dialog?.kind === "transfer"} onClose={closeDialog} title="入金／出金">
            {dialog?.kind === "transfer" && (
              <TransferForm
                account={live ?? account}
                busy={busy}
                error={formError}
                onSubmit={transfer}
                onCancel={closeDialog}
              />
            )}
          </PaperDialog>

          <PaperDialog open={dialog?.kind === "archive"} onClose={closeDialog} title="封存帳戶">
            <div className="paper-form">
              <p>
                封存「{account.name}」後，它會從帳戶清單消失，你就不能再對它下單。
                {account.positions_count > 0 || account.working_orders > 0
                  ? "目前還有持股或委託中的單，它們會一併停止更新。"
                  : ""}
              </p>
              {formError && <p className="inline-error" role="alert">{formError}</p>}
              <div className="paper-actions">
                <button type="button" className="button" onClick={closeDialog} disabled={busy}>取消</button>
                <button type="button" className="button danger" onClick={archive} disabled={busy}>
                  {busy ? "封存中…" : "確認封存"}
                </button>
              </div>
            </div>
          </PaperDialog>
        </>
      )}
    </div>
  );
}
