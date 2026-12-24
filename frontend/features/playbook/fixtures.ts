/**
 * Sample API answers for component tests and for building screens before the backend exists:
 * one verdict per status and state, plus today, rules, record, holdings and debates. The
 * numbers are made up; the sentences stand in for the backend's text.
 */
import type {
  Condition,
  DebateSide,
  Fact,
  HoldingVerdict,
  HoldingsResponse,
  Level,
  Odds,
  OddsSet,
  PlaybookDebate,
  PlaybookToday,
  PlaybookTrade,
  PlaybookVerdict,
  RecordResponse,
  RulebookRef,
  RulesResponse,
  TodayEntry,
} from "@/lib/api/playbook";

export const DISCLAIMER = "歷史統計，不是投資建議；過去的結果不代表未來。本站不會替你下單。";

export const RULEBOOK: RulebookRef = {
  id: "quarter_line_lists",
  version: 1,
  label: "季線＋雙名單 v1",
  designed_on: "2026-12-23",
  active_since: "2026-12-24",
  stats_checked: false,
};

export const ODDS: Odds = {
  trades: 1240,
  entry_dates: 280,
  unfilled: 31,
  open_trades: 12,
  void: 0,
  win_rate_pct: 47,
  avg_win_pct: 14,
  avg_loss_pct: -7,
  payoff: 2,
  breakeven_win_pct: 33.3,
  expectancy_pct: 2.1,
  median_pct: -0.8,
  worst_pct: -41,
  win_rate_low: 43,
  win_rate_high: 51,
  expectancy_low: 0.6,
  expectancy_high: 3.7,
  mae_p90_pct: -18,
  median_sessions: 34,
  baseline_pct: 0.9,
  excess_pct: 1.2,
  by_year: [
    {
      label: "2024",
      first_day: "2024-01-05",
      last_day: "2024-12-27",
      trades: 180,
      expectancy_pct: 2.8,
      win_rate_pct: 49,
      payoff: 2.1,
      median_pct: -0.2,
      excess_pct: 1.4,
    },
    {
      label: "2025",
      first_day: "2025-01-03",
      last_day: "2025-12-26",
      trades: 4,
      expectancy_pct: 3.1,
      win_rate_pct: null,
      payoff: null,
      median_pct: null,
      excess_pct: null,
    },
  ],
  early: {
    label: "前段",
    first_day: "2019-05-03",
    last_day: "2022-12-30",
    trades: 610,
    expectancy_pct: 1.8,
    win_rate_pct: 46,
    payoff: 1.9,
    median_pct: -1,
    excess_pct: 0.9,
  },
  late: {
    label: "後段",
    first_day: "2023-01-06",
    last_day: "2026-12-18",
    trades: 630,
    expectancy_pct: 2.4,
    win_rate_pct: 48,
    payoff: 2.1,
    median_pct: -0.6,
    excess_pct: 1.5,
  },
  after_design_trades: 0,
  first_day: "2019-05-03",
  last_day: "2026-12-18",
  designed_on: "2026-12-23",
};

export const ODDS_IGNORED: Odds = {
  ...ODDS,
  trades: 1780,
  entry_dates: 390,
  win_rate_pct: 42,
  avg_win_pct: 13,
  avg_loss_pct: -8,
  payoff: 1.63,
  breakeven_win_pct: 38,
  expectancy_pct: 0.8,
  median_pct: -2.4,
};

const condition = (
  key: string,
  label: string,
  status: Condition["status"],
  actual_text: string,
  required_text: string,
  needed_text = "",
  in_stats = true,
): Condition => ({ key, label, status, actual_text, required_text, needed_text, in_stats, fact_ids: [] });

const LISTED = condition("listed", "營收驚奇名單", "pass", "第 3 名", "名單日前 20 名");
const MARKET_RULE =
  "加權指數收盤連續 3 日站上 60 日均線（季線）才進新股票；連續 3 日跌破就轉為空手，不進新股票。";
const MARKET_OFF = condition(
  "market",
  "大盤規則",
  "fail",
  "加權指數 37,300 點，低於 60 日均線 6.4%",
  MARKET_RULE,
  "還差 +6.8% 才到今天的均線；均線每天會變，近 5 日下移 430 點",
);
const MARKET_ON = condition("market", "大盤規則", "pass", "加權指數 41,200 點，高於 60 日均線 3.4%", MARKET_RULE);

const EXITS: Condition[] = [
  condition("market_off", "大盤轉弱", "fail", "大盤規則持股中", "大盤規則轉為空手。"),
  condition("rank_drop", "掉出名單", "fail", "第 3 名", "檢查日名次大於 60", "還差 57 名"),
];

const FACTS: Fact[] = [
  {
    id: "price.close",
    label: "收盤",
    value: 300,
    unit: "元",
    text: "300 元",
    as_of: "2026-12-23",
    source: "證交所／櫃買中心日收盤行情",
    grade: "untested",
    in_stats: false,
  },
  {
    id: "stock.rank.surprise",
    label: "營收驚奇名單日名次",
    value: 3,
    unit: "名",
    text: "第 3 名",
    as_of: "2026-12-18",
    source: "本站選股快照",
    grade: "tested_useful",
    in_stats: true,
  },
  {
    id: "market.distance_pct",
    label: "大盤與均線距離",
    value: -6.4,
    unit: "%",
    text: "-6.4%",
    as_of: "2026-12-23",
    source: "大盤指數收盤",
    grade: "untested",
    in_stats: true,
  },
];

const level = (
  key: string,
  label: string,
  price: number,
  change_pct: number,
  note = "",
  loss_per_100k: number | null = null,
): Level => ({ key, label, price, change_pct, note, in_rules: false, loss_per_100k });

const LEVELS: Level[] = [
  level("close", "收盤", 300, 0),
  level("ma20", "20 日均線價", 288, -4),
  level("ma60", "60 日均線價", 271, -9.7),
  level("high60", "60 日高點", 318, 6),
  level("low60", "60 日低點", 232, -22.7),
  level("chase_line", "追高提醒線", 312, 4, "收盤加一個平常日波動"),
  level("limit_up", "隔日漲停", 330, 10),
  level("limit_down", "隔日跌停", 270, -10),
  level("typical_deep_dip", "常見的最深回落", 246, -18, "心理準備，不是停損點", 18600),
];

const BASE: PlaybookVerdict = {
  symbol: "2383.TW",
  name: "示例電子",
  market: "TW",
  as_of: "2026-12-23",
  review_date: "2026-12-18",
  data_complete: true,
  data_note: null,
  rulebook: RULEBOOK,
  setup: {
    key: "surprise",
    label: "營收驚奇",
    rank: 3,
    rank_now: 5,
    evidence_grade: "enough",
  },
  also_matches: [],
  status: "wait",
  headline: "這檔在名單內，大盤還沒轉強",
  status_reason: "大盤規則目前空手，轉為可進場後才動作。",
  entry: {
    conditions: [LISTED, MARKET_OFF],
    when_text: "每週最後一個交易日檢查名單，名單 5 個交易日內有效；有效期內第一次符合進場條件時，規則的做法是在下一個交易日收盤買。",
    valid_until: null,
    sessions_left: null,
  },
  exits: {
    conditions: EXITS,
    when_text: "任一條件成立，下一個交易日收盤賣出。",
    next_review_text: "下次檢查名單：12/25 收盤後",
  },
  avoid: [],
  levels: LEVELS,
  contradictions: [
    { key: "listed_market_off", text: "在名單內，但大盤空手。", fact_ids: ["market.distance_pct"] },
  ],
  odds: ODDS,
  odds_if_market_ignored: ODDS_IGNORED,
  odds_state: "ready",
  evidence_grade: "enough",
  holding: null,
  facts: FACTS,
  missing: [],
  disclaimer: DISCLAIMER,
};

const ENTER: PlaybookVerdict = {
  ...BASE,
  status: "enter",
  headline: "符合進場條件",
  status_reason: "名單與大盤規則都通過。",
  entry: {
    ...BASE.entry,
    conditions: [LISTED, MARKET_ON],
    when_text: "規則的做法是下一個交易日收盤買。",
    valid_until: "2026-12-25",
    sessions_left: 2,
  },
  contradictions: [],
};

const AVOID: PlaybookVerdict = {
  ...BASE,
  status: "avoid",
  headline: "符合避開條件：處置股",
  status_reason: "規則遇到處置股不進場。",
  avoid: [{ key: "disposition", label: "處置股", text: "處置股不進場。目前公告到 12/31；結束後要等下一次名單日重新判斷，不是隔天就能進場。", fact_ids: ["risk.disposition", "risk.disposition_until"] }],
};

const NOT_LISTED: PlaybookVerdict = {
  ...BASE,
  symbol: "2330.TW",
  name: "示例晶圓",
  setup: null,
  status: "not_listed",
  headline: "不在名單",
  status_reason: "規則對這檔沒有意見，不代表會跌。",
  entry: { ...BASE.entry, conditions: [{ ...LISTED, status: "fail", actual_text: "第 212 名" }] },
  contradictions: [],
  odds: null,
  odds_if_market_ignored: null,
  odds_state: "unavailable",
  evidence_grade: null,
};

const INSUFFICIENT: PlaybookVerdict = {
  ...NOT_LISTED,
  symbol: "7799.TWO",
  name: "示例新掛牌",
  market: "TWO",
  status: "insufficient",
  headline: "資料不足",
  status_reason: "上市時間太短，名單需要的資料還不齊。",
  entry: { ...BASE.entry, conditions: [{ ...LISTED, status: "unknown", actual_text: "無資料" }] },
  levels: [LEVELS[0]],
  facts: [FACTS[0]],
  missing: [{ id: "revenue.surprise", label: "營收驚奇" }],
};

const COMPUTING: PlaybookVerdict = {
  ...BASE,
  headline: "歷史勝率計算中",
  status_reason: "統計還沒算完，先不給可進場。",
  setup: { ...BASE.setup!, evidence_grade: null },
  entry: { ...BASE.entry, conditions: [LISTED, MARKET_ON] },
  contradictions: [],
  odds: null,
  odds_if_market_ignored: null,
  odds_state: "computing",
  evidence_grade: null,
};

const ETF_HOLDING_TEXT = "ETF 不在規則範圍，沒有出場條件；大盤條件與參考價位仍可看。";

const ETF: PlaybookVerdict = {
  ...NOT_LISTED,
  symbol: "0050.TW",
  name: "示例 ETF",
  headline: "ETF 只看大盤條件與價位",
  status_reason: "選股名單不含 ETF。",
  entry: { ...BASE.entry, conditions: [MARKET_OFF], when_text: "ETF 不在規則的進場範圍。" },
  exits: { conditions: [], when_text: ETF_HOLDING_TEXT, next_review_text: "" },
  facts: [FACTS[0], FACTS[2]],
};

export const HOLDING_HOLD: HoldingVerdict = {
  status: "hold",
  headline: "目前沒有出場條件成立。",
  entry_date: "2026-11-23",
  cost_price: 268,
  pnl_pct: 11.9,
  return_pct: 10.4,
  conditions: EXITS,
  triggered: [],
  rule_bought: true,
  note: null,
};

export const HOLDING_WATCH: HoldingVerdict = {
  ...HOLDING_HOLD,
  status: "watch",
  headline: "名次第 57，掉出前 60 名就符合出場條件。",
  cost_price: null,
  pnl_pct: null,
  conditions: [EXITS[0], { ...EXITS[1], actual_text: "第 57 名", needed_text: "還差 3 名" }],
};

export const HOLDING_EXIT: HoldingVerdict = {
  ...HOLDING_HOLD,
  status: "exit",
  headline: "大盤轉弱（12/22）",
  conditions: [
    { ...EXITS[0], status: "pass", actual_text: "大盤規則空手", needed_text: "" },
    EXITS[1],
  ],
  triggered: [
    {
      key: "market_off",
      label: "大盤轉弱",
      trigger_date: "2026-12-22",
      text: "大盤規則已轉空手；規則的做法是下一個交易日收盤賣出。",
    },
  ],
  rule_bought: false,
  note: "這檔不是依規則買的，歷史勝率不適用。",
};

/** Weak again, and out of the list since an earlier review. */
export const HOLDING_EXIT_TWO: HoldingVerdict = {
  ...HOLDING_EXIT,
  headline: "大盤轉弱（11/11）、掉出名單（12/11）",
  triggered: [
    { ...HOLDING_EXIT.triggered[0], trigger_date: "2026-11-11" },
    {
      key: "rank_drop",
      label: "掉出名單",
      trigger_date: "2026-12-11",
      text: "週檢查日名次掉出前 60 名，或失去名次。規則的做法是下一個交易日收盤賣出。",
    },
  ],
};

const HOLDING_ETF: HoldingVerdict = {
  ...HOLDING_HOLD,
  headline: "規則沒有意見。",
  conditions: [],
  rule_bought: false,
  note: ETF_HOLDING_TEXT,
};

/** One verdict per status and state. */
export const VERDICTS = {
  enter: ENTER,
  wait: BASE,
  avoid: AVOID,
  notListed: NOT_LISTED,
  insufficient: INSUFFICIENT,
  computing: COMPUTING,
  etf: ETF,
  holding: { ...BASE, holding: HOLDING_HOLD },
  holdingWatch: { ...BASE, holding: HOLDING_WATCH },
  exitTriggered: { ...BASE, holding: HOLDING_EXIT },
  etfHolding: { ...ETF, holding: HOLDING_ETF },
} satisfies Record<string, PlaybookVerdict>;

const entry: TodayEntry = {
  symbol: "2383.TW",
  name: "示例電子",
  market: "TW",
  rank: 3,
  rank_now: 5,
  status: "wait",
  reason_text: "等大盤轉為可進場",
  is_new: false,
  weeks_on_list: 3,
  listed_text: "連續上榜 3 週（未測試過預測力）",
  on_both_lists: true,
  close: 300,
  change_pct: 1.4,
};

/** The usual day while the market rule is out: a watch list, nothing to enter. */
export const TODAY: PlaybookToday = {
  as_of: "2026-12-23",
  review_date: "2026-12-18",
  data_complete: true,
  data_note: null,
  rulebook: RULEBOOK,
  market: {
    exposure: 0,
    state_text: "大盤規則：空手，今天不進新股票",
    change_text: "什麼時候改變：加權指數收盤連續 3 日站上 60 日均線（現在 37,300 點，均線 39,850 點，差 +6.8%）。均線近 5 日下移 430 點。目前還在均線下方，連續日數還沒開始算。",
    summary_text: "這條規則 84 次出場只有 26 次買回更便宜，價值在躲開少數幾次大跌。",
  },
  lists: [
    {
      setup: "surprise",
      label: "營收驚奇",
      odds: ODDS,
      odds_state: "ready",
      evidence_grade: "enough",
      entries: [
        entry,
        {
          ...entry,
          symbol: "2345.TW",
          name: "示例網通",
          rank: 8,
          rank_now: null,
          is_new: true,
          weeks_on_list: 1,
          listed_text: "本週新上榜",
          on_both_lists: false,
          close: null,
          change_pct: null,
        },
      ],
    },
    {
      setup: "chips",
      label: "強勢籌碼",
      odds: null,
      odds_state: "computing",
      evidence_grade: null,
      entries: [{ ...entry, rank: 6 }],
    },
  ],
  dropped: [{ setup: "chips", symbol: "3017.TW", name: "示例散熱" }],
  refresh_text: "名單每週最後一個交易日收盤後更新。",
  record_line: {
    closed: 12,
    wins: 5,
    losses: 7,
    open: 4,
    text: "上線以來結束 12 筆：5 賺 7 賠，筆數太少還不算勝率。",
  },
  disclaimer: DISCLAIMER,
};

export const TODAY_ENTER: PlaybookToday = {
  ...TODAY,
  market: {
    exposure: 1,
    state_text: "大盤規則：持股中，可以進場",
    change_text: "什麼時候改變：加權指數收盤連續 3 日跌破 60 日均線（現在 41,200 點，均線 39,850 點，差 -3.3%）。均線近 5 日上移 120 點。目前還在均線上方，連續日數還沒開始算。",
    summary_text: TODAY.market!.summary_text,
  },
  lists: [
    { ...TODAY.lists[0], entries: [{ ...entry, status: "enter", reason_text: "符合進場條件" }] },
  ],
};

/** The review day's snapshot predates the lists' indicators: no list, and the reason why. */
export const UNRANKED_NOTE =
  "12/18 的選股資料沒有這份名單需要的指標（指標是之後才加入的），下一次名單更新後才會有名單。";

export const TODAY_UNRANKED: PlaybookToday = {
  ...TODAY,
  lists: TODAY.lists.map((list) => ({ ...list, entries: [], note: UNRANKED_NOTE })),
  dropped: [],
};

export const TODAY_INCOMPLETE: PlaybookToday = {
  ...TODAY,
  as_of: "2026-12-22",
  data_complete: false,
  data_note: "今天的融資融券還沒公布，以下是 12/22 的結論。",
};

export const TODAY_FIRST_RUN: PlaybookToday = {
  as_of: null,
  review_date: null,
  data_complete: false,
  data_note: "第一次計算中",
  rulebook: RULEBOOK,
  market: null,
  lists: [],
  dropped: [],
  refresh_text: "",
  record_line: null,
  disclaimer: DISCLAIMER,
};

const ODDS_SET: OddsSet = {
  setup: "surprise",
  label: "營收驚奇",
  normal: ODDS,
  market_ignored: ODDS_IGNORED,
  evidence_grade: "enough",
};

export const RULES: RulesResponse = {
  active_id: RULEBOOK.id,
  rulebooks: [
    {
      ...RULEBOOK,
      status: "active",
      setups: [
        { key: "surprise", label: "營收驚奇" },
        { key: "chips", label: "強勢籌碼" },
      ],
      plain_text: ["大盤：加權指數收盤連續 3 日站上季線才進新股票。", "出場：大盤轉弱，或名次掉出前 60 名。"],
      odds_by_setup: { surprise: ODDS_SET },
    },
    {
      ...RULEBOOK,
      id: "revenue_hold",
      label: "營收公布後抱 60 日 v1",
      designed_on: "2026-12-24",
      active_since: null,
      status: "shadow",
      setups: [{ key: "surprise", label: "營收驚奇" }],
      plain_text: ["進場：每月營收公布後的第一個檢查日。", "出場：漲到停利價先賣一半，其餘抱到期。"],
      odds_by_setup: {
        surprise: {
          ...ODDS_SET,
          normal: { ...ODDS, win_rate_pct: 58, payoff: 1.2, avg_win_pct: 9.6, avg_loss_pct: -8 },
          market_ignored: null,
        },
      },
    },
  ],
  disclaimer: DISCLAIMER,
};

const TRADE: PlaybookTrade = {
  id: "00000000-0000-4000-8000-000000000001",
  rulebook_id: RULEBOOK.id,
  version: 1,
  setup: "surprise",
  symbol: "2383.TW",
  name: "示例電子",
  review_date: "2026-11-20",
  book: "live",
  state: "closed",
  signal_date: "2026-11-20",
  entry_date: "2026-11-23",
  entry_close: 268,
  exit_date: "2026-12-14",
  exit_close: 290,
  exit_reason: "rank_drop",
  net_return_pct: 7.4,
  baseline_pct: 1.1,
  index_return_pct: 0.6,
  mae_pct: -4.2,
  sessions: 15,
  note: null,
};

const PENDING: PlaybookTrade = {
  ...TRADE,
  id: "00000000-0000-4000-8000-000000000002",
  symbol: "2345.TW",
  name: "示例網通",
  state: "unfilled",
  entry_date: null,
  entry_close: null,
  exit_date: null,
  exit_close: null,
  exit_reason: null,
  net_return_pct: null,
  baseline_pct: null,
  index_return_pct: null,
  mae_pct: null,
  sessions: 0,
  note: "連續漲停買不到，超過有效期。",
};

export const RECORD: RecordResponse = {
  summaries: [
    {
      rulebook_id: RULEBOOK.id,
      version: 1,
      setup: "surprise",
      setup_label: "營收驚奇",
      book: "live",
      closed: 12,
      wins: 5,
      losses: 7,
      open: 4,
      unfilled: 1,
      void: 0,
      open_avg_pct: -1.3,
      live_odds: null,
      historical_odds: ODDS,
      entry_weeks: 5,
      comparison_text: "已結束 12 筆：5 賺 7 賠，筆數太少還不算勝率。",
      warning_text: null,
    },
  ],
  trades: [TRADE, PENDING],
  total: 2,
  disclaimer: DISCLAIMER,
};

export const HOLDINGS: HoldingsResponse = {
  items: [
    {
      symbol: "2383.TW",
      name: "示例電子",
      entry_date: "2026-11-23",
      cost_price: 268,
      holding: HOLDING_HOLD,
      disclaimer: DISCLAIMER,
    },
    {
      symbol: "2345.TW",
      name: "示例網通",
      entry_date: "2026-12-01",
      cost_price: null,
      holding: null,
      disclaimer: DISCLAIMER,
    },
  ],
  disclaimer: DISCLAIMER,
};

export const DEBATE_RUNNING: PlaybookDebate = {
  id: "00000000-0000-4000-8000-0000000000d1",
  symbol: "2383.TW",
  as_of: "2026-12-23",
  status: "running",
  stage: "arguing",
  model: "sample-model",
  prompt_version: "playbook_debate_v3",
  started_at: "2026-12-23T12:00:00Z",
  finished_at: null,
  seconds: null,
  error: null,
  result: null,
  disclaimer: DISCLAIMER,
};

/** A debate stored before v3: no rule, no ceilings, and none of the newer top-level fields. */
export const DEBATE_DONE: PlaybookDebate = {
  ...DEBATE_RUNNING,
  status: "done",
  stage: "done",
  finished_at: "2026-12-23T12:01:10Z",
  seconds: 70,
  result: {
    view: "caution",
    summary: [{ text: "名單條件成立，但大盤規則還沒通過。", fact_id: null }],
    bull: {
      claims: [
        {
          id: "B1",
          parts: [
            { text: "營收驚奇", fact_id: null },
            { text: "第 3 名", fact_id: "stock.rank.surprise" },
          ],
          checks: [],
          fact_ids: ["stock.rank.surprise"],
          status: "accepted",
          verdict: "stands",
          reason: [{ text: "研究驗證過的名單。", fact_id: null }],
        },
      ],
      strongest: "B1",
      concede: {
        fact_id: "market.distance_pct",
        parts: [{ text: "大盤仍在季線下。", fact_id: null }],
      },
      note: null,
    },
    bear: {
      claims: [
        {
          id: "S1",
          parts: [
            { text: "大盤距季線 ", fact_id: null },
            { text: "-6.4%", fact_id: "market.distance_pct" },
          ],
          checks: [],
          fact_ids: ["market.distance_pct"],
          status: "accepted",
          verdict: "stands",
          reason: [{ text: "規則本身就不進場。", fact_id: null }],
        },
        {
          id: "S2",
          parts: [{ text: "股價已經跌破均線。", fact_id: null }],
          checks: [{ left: "price.close", op: "lt", right: "price.ma60", holds: false, text: "收盤低於季線：不成立" }],
          fact_ids: [],
          status: "returned",
          verdict: null,
          reason: [{ text: "引用不符，已退回", fact_id: null }],
        },
      ],
      strongest: "S1",
      concede: {
        fact_id: "stock.rank.surprise",
        parts: [{ text: "名單排名很前面。", fact_id: null }],
      },
      note: null,
    },
    watch_items: [{ parts: [{ text: "留意大盤是否站回季線。", fact_id: null }], fact_ids: ["market.distance_pct"] }],
    facts: [FACTS[1], FACTS[2]],
  },
};

/** A finished v3 debate that agrees: the usual, short case. Also has what v2 rows never had. */
export const DEBATE_V3: PlaybookDebate = {
  ...DEBATE_DONE,
  prompt_version: "playbook_debate_v3",
  outdated: false,
  changes: [],
  preview: null,
  result: {
    ...DEBATE_DONE.result!,
    rule: { status: "wait", headline: "這檔在名單內，大盤還沒轉強", close: 300, market_state: "空手" },
    view: "agree",
    summary: [
      { text: "營收驚奇排", fact_id: null },
      { text: "第 3 名", fact_id: "stock.rank.surprise" },
      { text: "，但 B2 的新聞還沒有數字支持。", fact_id: null },
    ],
    bull: {
      claims: [
        ...DEBATE_DONE.result!.bull.claims.map((claim) => ({ ...claim, max_verdict: "stands" as const, ceiling_note: null })),
        {
          id: "B2",
          parts: [
            { text: "近期新聞", fact_id: null },
            { text: "「示例電子新廠下月量產，法人看好明年出貨成長」", fact_id: "news.1" },
            { text: "，與營收方向一致。", fact_id: null },
          ],
          checks: [],
          fact_ids: ["news.1"],
          status: "accepted",
          verdict: "weak",
          reason: [{ text: "與B1重複，新聞本身沒有提供數字。", fact_id: null }],
          max_verdict: "weak",
          ceiling_note: "沒有引用支持這一方、又經過回測驗證的個股數據，程式判定最高只能算薄弱。",
        },
      ],
      strongest: "B1",
      concede: DEBATE_DONE.result!.bull.concede,
      note: null,
    },
    watch_items: [
      {
        parts: [
          { text: "大盤與均線距離由 ", fact_id: null },
          { text: "-6.4%", fact_id: "market.distance_pct" },
          { text: " 轉正，才會開始計算進場條件。", fact_id: null },
        ],
        fact_ids: ["market.distance_pct"],
      },
    ],
    facts: [
      ...DEBATE_DONE.result!.facts,
      {
        id: "news.1",
        label: "新聞標題",
        value: "示例電子新廠下月量產，法人看好明年出貨成長",
        unit: "",
        text: "「示例電子新廠下月量產，法人看好明年出貨成長」",
        as_of: "2026-12-22",
        source: "示例財經網",
        grade: "untested",
        in_stats: false,
      },
    ],
  },
};

/** An earlier debate that is still readable after the evidence moved on. */
export const DEBATE_OUTDATED: PlaybookDebate = {
  ...DEBATE_V3,
  outdated: true,
  changes: ["規則結論：等待 → 可進場", "營收驚奇名單日名次：第 3 名 → 第 5 名"],
};

/** Outdated and stored before the rule conclusion was: nothing says what it was about. */
export const DEBATE_OUTDATED_V2: PlaybookDebate = {
  ...DEBATE_DONE,
  outdated: true,
  changes: ["辯論的格式已更新，重新辯論會用新版。", "那天的規則結論沒有存下來，無法比較結論有沒有變。"],
};

const unruled = (side: DebateSide): DebateSide => ({
  ...side,
  claims: side.claims.map((claim) => ({ ...claim, verdict: null, reason: claim.status === "returned" ? claim.reason : [] })),
});

export const DEBATE_PREVIEW: PlaybookDebate = {
  ...DEBATE_RUNNING,
  prompt_version: "playbook_debate_v3",
  stage: "judging",
  preview: {
    bull: unruled(DEBATE_V3.result!.bull),
    bear: unruled(DEBATE_V3.result!.bear),
    facts: DEBATE_V3.result!.facts,
  },
};

/** The rules have no entry conclusion on this stock, so there is nothing to agree with. */
export const DEBATE_NOT_LISTED: PlaybookDebate = {
  ...DEBATE_V3,
  symbol: "2330.TW",
  result: {
    ...DEBATE_V3.result!,
    rule: { status: "not_listed", headline: "不在名單", close: 300, market_state: "空手" },
  },
};

export const DEBATE_ENTER_CAUTION: PlaybookDebate = {
  ...DEBATE_V3,
  result: {
    ...DEBATE_V3.result!,
    rule: { status: "enter", headline: "符合進場條件", close: 300, market_state: "可進場" },
    view: "caution",
  },
};

export const DEBATE_FAILED: PlaybookDebate = {
  ...DEBATE_RUNNING,
  status: "failed",
  stage: "judging",
  finished_at: "2026-12-23T12:02:00Z",
  seconds: 120,
  error: "辯論失敗，額度已退回。",
};
