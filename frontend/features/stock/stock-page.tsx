"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useMemo } from "react";
import { EmptyState } from "@/components/empty-state";
import { SearchIcon } from "@/components/icons";
import { WatchlistStar } from "@/components/watchlist-star";
import { ChipPanel } from "@/features/signal/chip-panel";
import { AlertsCard, FactorsCard, type SourcedAlert } from "@/features/signal/evidence-cards";
import { VerdictHero } from "@/features/signal/verdict-hero";
import { paperLink } from "@/features/paper/paper-math";
import { StockPlaybook } from "@/features/playbook/stock-playbook";
import { useDebate } from "@/features/playbook/use-debate";
import { StockPenalties } from "@/features/regulator/stock-penalties";
import { StockSentiment } from "@/features/sentiment/stock-sentiment";
import { StockTimelineCard } from "@/features/timeline/timeline-card";
import { bothUnavailable, useStockSentiment } from "@/features/sentiment/use-sentiment";
import { AiRail } from "@/features/terminal/ai-rail";
import { useNow } from "@/features/terminal/rail-now";
import { useSession } from "@/lib/api/session";
import { useDashboard } from "@/lib/dashboard-context";
import { useLiveQuotes } from "@/lib/live-quotes";
import { searchInstruments } from "@/lib/api/endpoints";
import { today } from "@/lib/format";
import { backtestHref, stockHref } from "@/lib/stock-routes";
import { isEtfSymbol } from "@/lib/symbols";
import { PriceChartCard } from "./price-chart-card";
import { profileAsOf } from "./profile/model";
import { StockProfileSection } from "./profile/profile-section";
import { QuickStockPanel } from "./quick-stock-panel";
import { pickHeaderPrice, stockTitle } from "./page/model";
import { SectionNav } from "./page/section-nav";
import { EvidenceSkeleton, VerdictPlaceholder } from "./page/signal-skeleton";
import { StockHeader } from "./page/stock-header";
import { useActiveSection, useHashScroll } from "./page/use-sections";
import { useStockOverview } from "./use-stock-overview";

const NO_SYMBOLS: string[] = [];

/**
 * `/stock/6488` has no market suffix, so it cannot say 上市 or 上櫃. Look the code up and replace
 * the URL with the full symbol; when the lookup fails, fall back to the listed market.
 */
function BareCodeRedirect({ code }: { code: string }) {
  const router = useRouter();
  useEffect(() => {
    const controller = new AbortController();
    const go = (symbol: string) => router.replace(stockHref(symbol) + window.location.hash);
    searchInstruments(code, { signal: controller.signal })
      .then((rows) => go(rows.find((row) => row.symbol.split(".")[0] === code)?.symbol ?? `${code}.TW`))
      .catch(() => {
        if (!controller.signal.aborted) go(`${code}.TW`);
      });
    return () => controller.abort();
  }, [code, router]);
  return (
    <p className="note" role="status">
      正在開啟 {code}…
    </p>
  );
}

/**
 * One stock's page at `/stock/<symbol>`. `symbol` is null when the path is not a full symbol;
 * `bareCode` is then set if it is a code without its market suffix.
 */
export function StockPage({ symbol, bareCode = null }: { symbol: string | null; bareCode?: string | null }) {
  if (!symbol && bareCode) return <BareCodeRedirect code={bareCode} />;
  if (!symbol) {
    return (
      <EmptyState
        icon={<SearchIcon size={22} />}
        title="查無此股票代號"
        action={
          <Link href="/screener" className="button primary">
            前往選股
          </Link>
        }
      >
        請確認網址中的代號（例如 2330.TW 或 6488.TWO）。按 ⌘K 可以搜尋股票。
      </EmptyState>
    );
  }
  // Keyed by symbol so the live stream, fallback price and tab state never carry over to the next stock.
  return <StockPageBody key={symbol} symbol={symbol} />;
}

function Cell({ id, className = "", children }: { id?: string; className?: string; children: ReactNode }) {
  return (
    <div id={id} className={`stock-sec ${className}`.trim()}>
      {children}
    </div>
  );
}

function StockPageBody({ symbol }: { symbol: string }) {
  const { query, signalData, error, refresh, instrumentName } = useDashboard();
  const { config } = useSession();
  const { signal: loadedSignal, marketEnvironment, chipFlow, loading, syncWait, cancelSync } = signalData;
  // The provider syncs query.symbol one effect after the route changes: compare with the page's symbol.
  const signal = loadedSignal?.symbol === symbol ? loadedSignal : null;
  const synced = query.symbol === symbol;
  const refreshing = Boolean(signal) && loading;

  // Exactly one live stream for this page; the chart and the AI rail share its quote.
  const liveEnabled = config?.quotes === true;
  const symbols = useMemo(() => [symbol], [symbol]);
  const stream = useLiveQuotes(liveEnabled ? symbols : NO_SYMBOLS);
  const quote = liveEnabled ? stream.quotes.get(symbol.toUpperCase()) : undefined;
  const overview = useStockOverview(symbol, 0);
  // The instrument name is resolved once the signal has loaded; until then (or when the full
  // analysis is not ready) the snapshot carries it.
  const overviewName = overview.data?.symbol === symbol ? overview.data.name || null : null;
  const name = (instrumentName?.symbol === symbol ? instrumentName.name || null : null) ?? overviewName;
  useEffect(() => {
    if (name) document.title = stockTitle(symbol, name);
  }, [symbol, name]);

  const now = useNow(5000);
  const price = pickHeaderPrice({
    quote,
    status: stream.status,
    now: now?.getTime() ?? null,
    overview: overview.data,
    symbol,
  });

  const asOfParam = /^\d{4}-\d{2}-\d{2}$/.test(query.asOf ?? "") ? (query.asOf as string) : null;
  const sentiment = useStockSentiment(symbol, asOfParam);
  const sentimentHidden = bothUnavailable(sentiment.media.view, sentiment.crowd.view);

  const ready = Boolean(signal) && synced;
  const activeSection = useActiveSection(ready);
  useHashScroll(ready, symbol);

  // One debate for this page: shown under the rule card, and only told to the rail.
  const debate = useDebate(symbol);
  const rail = (
    <div className="stock-rail">
      <AiRail symbol={symbol} name={name} quote={quote} showSignal={false} variant="page" debate={debate} />
    </div>
  );

  const etf = isEtfSymbol(symbol);
  // First in #summary in all three states below, so it stays mounted while the signal arrives.
  const playbook = (
    <StockPlaybook symbol={symbol} debate={debate} pastDate={asOfParam !== null && asOfParam < today()} />
  );
  let body: ReactNode;
  if (!signal || !synced) {
    if (synced && (syncWait || (error && !loading))) {
      // No full signal yet (history still being prepared, too short, or the wait ran out):
      // the instant snapshot view with the status of the full analysis.
      body = (
        <div className="stock-grid">
          <Cell id="summary" className="stock-main">
            {playbook}
            <QuickStockPanel
              symbol={symbol}
              syncWait={syncWait}
              signalLoading={loading}
              onCancelSync={cancelSync}
              onReload={() => refresh()}
            />
          </Cell>
          {rail}
        </div>
      );
    } else {
      body = (
        <div className="stock-grid" aria-busy="true">
          <Cell id="summary" className="stock-main">
            {playbook}
            <VerdictPlaceholder />
          </Cell>
          {rail}
          <Cell className="stock-main">
            <EvidenceSkeleton />
          </Cell>
        </div>
      );
    }
  } else {
    const alerts: SourcedAlert[] = [
      ...(signal.alerts ?? []).map((a) => ({ ...a, source: "symbol" as const })),
      ...(chipFlow?.alerts ?? []).map((a) => ({ ...a, source: "chip" as const })),
      ...(marketEnvironment?.alerts ?? []).map((a) => ({ ...a, source: "market" as const })),
    ];
    const dim = refreshing ? " is-refreshing" : "";
    body = (
      <div className="stock-grid">
        <Cell id="summary" className="stock-main">
          {playbook}
          <VerdictHero signal={signal} name={name} alertCount={alerts.length} refreshing={refreshing} showIdentity={false} />
        </Cell>
        {rail}
        <Cell id="chart" className={`stock-main${dim}`}>
          <PriceChartCard
            symbol={signal.symbol}
            name={name}
            asOf={signal.as_of}
            liveAsOf={!refreshing ? query.asOf : undefined}
            liveFeed={{ quote, status: stream.status }}
          />
        </Cell>
        <Cell id="evidence" className={`stock-main evidence${dim}`}>
          <div className="section-title">
            <h2>分數組成與相關提示</h2>
            <p>五項因子組成訊號分數；異常提示另外列出，不計入分數。展開細節可查看原始數值。</p>
          </div>
          <div className="grid">
            <div className="span-5">
              <FactorsCard signal={signal} />
            </div>
            <div className="span-7">
              <AlertsCard alerts={alerts} />
            </div>
          </div>
        </Cell>
        {!sentimentHidden && (
          <Cell id="sentiment" className={`stock-main sentiment${dim}`}>
            <StockSentiment state={sentiment} />
          </Cell>
        )}
        {!etf && (
          <Cell id="timeline" className={`stock-main${dim}`}>
            <StockTimelineCard symbol={signal.symbol} asOf={asOfParam} />
          </Cell>
        )}
        <StockPenalties symbol={symbol} asOf={query.asOf} />
        <Cell id="profile" className="stock-main">
          {etf ? (
            // Price-based analysis applies to an ETF; filings, holders and chip data do not exist for it.
            <EmptyState icon={<SearchIcon size={22} />} title="個股全貌">
              ETF 不適用個股財報與籌碼分析。
            </EmptyState>
          ) : (
            <StockProfileSection symbol={signal.symbol} asOf={profileAsOf(query.asOf, signal.as_of)} />
          )}
        </Cell>
        <Cell id="chips" className={`stock-main${dim}`}>
          <ChipPanel chipFlow={chipFlow} />
        </Cell>
        <Cell className="stock-main">
          <div className="stock-next">
            <h2>下一步</h2>
            <div className="stock-next-actions">
              <Link href={backtestHref(symbol)} className="button primary">
                回測這檔
              </Link>
              <Link href={paperLink(symbol, "buy")} className="button">
                模擬買進
              </Link>
              {/* The watchlist does not take ETFs yet. */}
              {!etf && <WatchlistStar symbol={symbol} size="regular" />}
            </div>
          </div>
        </Cell>
      </div>
    );
  }

  return (
    <div className="stock-page">
      <StockHeader symbol={symbol} name={name} price={price} liveEnabled={liveEnabled} />
      <SectionNav active={activeSection} hideSentiment={sentimentHidden} />
      {body}
    </div>
  );
}
