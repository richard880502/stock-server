import type { Odds, OddsSlice, OddsState } from "@/lib/api/playbook";
import { formatSigned } from "@/lib/format";
import "./playbook.css";

/*
 * The only component that shows a win rate. A win rate is never printed alone: payoff, mean
 * per trade, median and the number of trades are in the same block, or none of them is.
 */

/** "+14%", "+2.1%", "−0.8%": one decimal only when there is one to show. */
const pct = (value: number) => {
  const rounded = Math.round(value * 10) / 10 || 0; // "|| 0": no "−0%"
  return `${formatSigned(rounded, Number.isInteger(rounded) ? 0 : 1)}%`;
};
const count = (value: number) => value.toLocaleString("zh-TW");
const ratio = (value: number) => value.toFixed(1);
const wins = (winRate: number) => Math.round(winRate);
const years = (first: string, last: string) => {
  const from = first.slice(0, 4);
  const to = last.slice(0, 4);
  return from === to ? from : `${from}–${to}`;
};

/** Why there are no numbers; null when there is nothing worth saying in a summary. */
const NO_ODDS: Record<OddsState, string | null> = {
  ready: "歷史成績暫時無法列出。",
  computing: "歷史勝率計算中。",
  insufficient: "歷史上的交易不夠，不列成績。",
  unavailable: null,
};

function Headline({ odds }: { odds: Odds }) {
  return (
    <p className="pb-odds-line">
      每 100 次約 {wins(odds.win_rate_pct)} 次賺、{100 - wins(odds.win_rate_pct)} 次賠｜賺平均 {pct(odds.avg_win_pct)}
      、賠平均 {pct(odds.avg_loss_pct)}（{ratio(odds.payoff)} 比 1）｜平均每次 {pct(odds.expectancy_pct)}｜中位數{" "}
      {pct(odds.median_pct)}
      {Number.isFinite(odds.median_sessions) && `｜通常持有約 ${count(Math.round(odds.median_sessions))} 個交易日`}
    </p>
  );
}

function Sample({ odds }: { odds: Odds }) {
  return (
    <p className="note">
      樣本 {count(odds.trades)} 筆、{count(odds.entry_dates)} 個進場日、{years(odds.first_day, odds.last_day)}
      ；規則訂於 {odds.designed_on}，之前的成績會偏樂觀。
    </p>
  );
}

function Slice({ slice }: { slice: OddsSlice }) {
  const { win_rate_pct: winRate, payoff, median_pct: median } = slice;
  return (
    <li>
      <strong>{slice.label}</strong>{" "}
      {winRate === null || payoff === null || median === null
        ? `${count(slice.trades)} 筆，沒有賺與賠兩邊的交易可比，不列成績`
        : `每 100 次約 ${wins(winRate)} 次賺｜賺賠比 ${ratio(payoff)}｜平均每次 ${pct(slice.expectancy_pct)}｜中位數 ${pct(median)}｜${count(slice.trades)} 筆`}
    </li>
  );
}

function Details({ odds, ignored }: { odds: Odds; ignored: Odds | null }) {
  const halves = [odds.early, odds.late].filter((slice): slice is OddsSlice => slice !== null);
  return (
    <details className="pb-details">
      <summary>看更多：大盤空手時仍照名單買、逐年、誤差範圍</summary>
      {ignored && (
        <div className="pb-odds-group">
          <h4>大盤空手時仍照名單買</h4>
          <Headline odds={ignored} />
          <Sample odds={ignored} />
        </div>
      )}
      {odds.by_year.length > 0 && (
        <div className="pb-odds-group">
          <h4>逐年</h4>
          <ul className="pb-slices num">
            {odds.by_year.map((slice) => (
              <Slice key={slice.label} slice={slice} />
            ))}
          </ul>
        </div>
      )}
      {halves.length > 0 && (
        <div className="pb-odds-group">
          <h4>前後段</h4>
          <ul className="pb-slices num">
            {halves.map((slice) => (
              <Slice key={slice.label} slice={slice} />
            ))}
          </ul>
        </div>
      )}
      <div className="pb-odds-group">
        <h4>誤差範圍與最差情況</h4>
        <ul className="pb-slices num">
          <li>
            勝率大約落在 {wins(odds.win_rate_low)}%–{wins(odds.win_rate_high)}%，平均每次大約落在{" "}
            {pct(odds.expectancy_low)} 到 {pct(odds.expectancy_high)}
          </li>
          <li>最差一筆 {pct(odds.worst_pct)}</li>
          <li>
            未成交 {count(odds.unfilled)} 筆、尚未結束 {count(odds.open_trades)} 筆
            {odds.void > 0 && `、作廢 ${count(odds.void)} 筆（單日變動超過漲跌停限制，價格不可比，不計入）`}
          </li>
        </ul>
      </div>
    </details>
  );
}

export function OddsLine({
  odds,
  state,
  statsChecked,
  ignored = null,
  variant = "full",
}: {
  odds: Odds | null;
  state: OddsState;
  statsChecked: boolean;
  /** Full variant only: the record of buying while the market rule said no. */
  ignored?: Odds | null;
  /** "short": one line for summaries (verdict head, home page). */
  variant?: "short" | "full";
}) {
  if (!odds) {
    const reason = NO_ODDS[state];
    if (variant === "short") return reason && <p className="pb-odds note">{reason}</p>;
    return <p className="pb-odds note">{reason ?? "這檔沒有適用的歷史成績。"}</p>;
  }
  const unchecked = !statsChecked && <p className="note pb-unchecked">初步計算，尚未與研究對帳</p>;
  if (variant === "short") {
    return (
      <div className="pb-odds is-short">
        <p className="pb-odds-line">
          每 100 次約 {wins(odds.win_rate_pct)} 次賺｜賺賠比 {ratio(odds.payoff)}｜平均每次 {pct(odds.expectancy_pct)}｜中位數{" "}
          {pct(odds.median_pct)}｜樣本 {count(odds.trades)} 筆
        </p>
        {unchecked}
      </div>
    );
  }
  return (
    <div className="pb-odds">
      <Headline odds={odds} />
      <p className="note">
        勝率超過 {Math.round(odds.breakeven_win_pct)}% 就能打平。
        {odds.baseline_pct !== null && `同期隨便買流動股平均 ${pct(odds.baseline_pct)}。`}
      </p>
      <Sample odds={odds} />
      {unchecked}
      <Details odds={odds} ignored={ignored} />
    </div>
  );
}
