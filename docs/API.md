# API notes

Routes are listed here by feature. Everything is under `/api/v1`; signed-in users only
unless stated otherwise.

## Paper trading (模擬交易)

### Site accounts (規則追蹤帳戶)

With `PLAYBOOK_PAPER_ENABLED` on, `GET /api/v1/paper/accounts` lists the site's accounts after
the caller's own, and every signed-in user may use every paper `GET` on them. Every other
method on them answers 403 `規則追蹤帳戶只能查看`. They do not count against `max_accounts`.
With the switch off they are not listed and answer 404.

New fields:

- Account objects: `follow` (`null` for one's own, else `{rulebook_id, mode, label}` with
  `mode` `rule` or `ignore_gate`) and `read_only` (boolean).
- Orders: `source` may be `playbook`.
- Performance report: a closed trade's `origin` may be `playbook`, and `by_origin` has a
  `playbook` entry.

### `GET /api/v1/playbook/paper`

Totals of the site accounts, at the same access level as `GET /api/v1/playbook/record`; 503
when the playbook is off. Money is integer NT$, percentages are percent.

```
{ enabled, slot_pct, initial_cash, notes: [string],
  accounts: [ { id, name, mode, label, started_at, equity, cash, cash_pct,
                total_return_pct, benchmark_return_pct | null, positions, working_orders,
                last_fill_at | null, buys_filled, sells_filled, skipped: {reason: count} } ] }
```

`enabled` is true when both `PLAYBOOK_PAPER_ENABLED` and `PAPER_TRADING_ENABLED` are on.
`accounts` is empty when it is false, or before the first run has created them. The answer is
kept for 60 seconds. `started_at` is a Taipei date; `benchmark_return_pct`
is TAIEX since then. `buys_filled` / `sells_filled` count filled orders (a board-lot and an
odd-lot order of one trade are two). Skip reasons are described in `docs/playbook.md`.

### `GET /api/v1/paper/accounts/{account_id}/performance`

Performance report of one paper account (績效報表). Owner only: signed in with a Google
account (API keys and anonymous callers get 403); an account that does not exist, is
archived, or belongs to another user answers 404 `找不到這個模擬帳戶`.

Query: `window` = `all` (default, since the last reset) | `1m` | `3m` | `ytd`; anything else
is 422. Percentages are in percent (1.5 = 1.5%), `win_rate` is a ratio, loss figures are
negative, money is NT$.

Response (`PerformanceReport`, see `domain/paper_performance.py`):

| field | meaning |
| --- | --- |
| `window`, `since`, `as_of` | the window, its first calendar day (null for `all`) and today (Taipei) |
| `sample` | `closed_trades`, `equity_days`, `min_trades` (5), `min_days` (20), `enough_trades`, `enough_days`, `open_positions` |
| `returns` | `start`, `end`, `base_date`; `account_return_pct` (time-weighted from the base close; for `all` the account header's total return); `compared_through`, `compared_account_return_pct`, `benchmark_return_pct` (加權指數), `excess_pct` over the same period (base through the last day with an index close, null when none); `benchmark_note`; `account_drawdown`, `benchmark_drawdown` |
| `points[]` | the first is the base (`base: true`, both indexes 100: the close before the window, or the opening cash); then per trading day `date`, `equity`, `account_index`, `benchmark_index` (null where that day has no index close, never a carried-over value), `net_transfer`, `drawdown_pct` |
| `trades` | closed-trade statistics: `count`, `wins`, `losses`, `flats`, `win_rate`, `avg_win`, `avg_loss`, `avg_win_pct`, `avg_loss_pct`, `payoff_ratio`, `profit_factor` (null without a loss), `expectancy`, `expectancy_pct`, `avg_holding_days`, `total_pnl`, `best`, `worst` |
| `by_origin` | the same statistics for `ai`, `manual` and `mixed` trades |
| `histogram[]` | `{lo, hi, count}` per P&L-percent bucket `[lo, hi)`; `lo`/`hi` null = open end; the bucket `{lo: 0, hi: 0}` holds trades with exactly zero P&L |
| `recent_trades[]` | up to 20 newest closed trades: `symbol`, `opened_on`, `closed_on`, `holding_days`, `cost`, `trading_pnl`, `dividends`, `pnl`, `pnl_pct`, `origin` |
| `insights[]` | `{code, text}` sentences from fixed rules that only describe the numbers, never from a model |
| `notes[]` | how the figures are windowed (the return starts at the base close; trades are those closed inside the window) |

Drawdown objects: `depth_pct` (<= 0), `peak_date`, `trough_date`, `recovered`,
`recovered_date`, `current_pct`. A series that never fell has depth 0 and null dates.

A closed trade is one holding cycle (zero shares to zero shares) with the paper book's own
realised P&L, fees and transaction tax included, plus dividends received in the cycle.
See the README section "Paper-trading performance report".

### `GET /api/v1/paper/accounts/{account_id}/review`

Daily holdings review of one paper account (每日持股檢視): for each holding what has been
reached, what is close and what changed. Owner only: signed in with a Google account (API
keys and anonymous callers get 403); an account that does not exist, is archived, or belongs
to another user answers 404 `找不到這個模擬帳戶`. Read only: it computes everything from
stored data, calls no model and never places or changes an order. Every sentence describes
what the data shows; none gives advice.

Query: `as_of` (optional date). Without it, or with today or a later date, the review is for
the latest stored session and the book as it is now. With a past date the review is
point-in-time: the fills and dividends up to that session, that session's official closes,
and only events, flags and dividend announcements published by the end of that date. A date
that is not a session (a weekend, a holiday) reviews the session before it. A date before the
account's current epoch began (its opening, or its last reset) answers 422 `這個日期早於帳戶
目前這一期的開始日…`. A malformed date is 422.

Response (`HoldingsReview`, see `domain/paper_review.py`). Percentages are in percent
(1.5 = 1.5%), money is NT$.

| field | meaning |
| --- | --- |
| `as_of`, `requested_as_of` | the session reviewed, and the past date asked for (null for the latest review) |
| `equity`, `cash` | account equity and cash at that point (equity = cash + holdings at the close) |
| `summary` | `positions`, then how many holdings are `action` (已觸及), `watch` (接近或變化), `info` (資訊 only) or `quiet`, and `text`, the one-line summary |
| `positions[]` | most prominent first (then by weight): `symbol`, `name`, `shares`, `lots`, `odd_shares`, `avg_cost`, `close`, `close_date` (both null without a stored close), `market_value`, `unrealized_pnl`, `unrealized_pct`, `weight_pct`, `opened_on`, `stop_loss`, `take_profit`, `stop_distance_pct`, `target_distance_pct`, `signal`, `severity`, `alerts[]`, `link` |
| `thresholds` | the numbers the rules compare against (band, concentration limits, look-ahead sessions, minimum flow size) |
| `notes[]` | what the review could not check, in plain Chinese (for example no conferences) |

`signal` is `{action, score, open_action, open_score}` (the stock's own quantitative signal
now, and as it could be seen on the session before the holding was bought; same benchmark
as the stock page) or null for a stock without stored daily history. `stop_loss` /
`take_profit` come from the accepted AI proposal the holding was bought through (null for a
manual buy). `stop_distance_pct` is `(stop - close) / close`, so a stop below the close is
negative.

Each alert is `{kind, severity, message, link}`: `severity` is `action` | `watch` | `info`,
`message` one plain sentence, `link` the stock page. Kinds:

| kind | when |
| --- | --- |
| `stop_loss` | close at or below the stop: `action`; within 3% above it: `watch` |
| `take_profit` | close at or above the target: `action`; within 3% below it: `watch` |
| `no_stop` | the holding has no stop price: `info` |
| `signal_turn` | signal is 暫停進場 or fell two categories: `action`; 降低風險 or fell one category since the buy: `watch` |
| `flow_reversal` | the three institutions were net buyers over the 5 sessions ending the session before the buy, and are net sellers over both the last 5 and the last 20 sessions, each net at least 0.5% of the last 20 sessions' volume: `watch` |
| `ex_date` | an ex-dividend / ex-rights date today or within the next 10 sessions (one alert per event): `watch` when today or within 2 sessions, else `info` |
| `risk_flag` | 處置股: `action`; 注意股: `watch` |
| `concentration` | the holding is at least 30% of equity: `watch`; at least 50%: `action` |

Investor conferences are not reviewed: there is no public structured source for them. See
the README section "Daily holdings review".

## Announcement and coverage timeline (公告與報導時間軸)

One company's official announcements and the media reports about it on a single time
line, and which came first. A report dated before an announcement is ordinary for previews of
scheduled events and for clarifications; a headline match cannot show who knew what. Read only: it is
computed from stored data at request time, calls no model and feeds no prompt or score.
The linking rule and its limits are in the README ("Announcement and coverage timeline").

### `GET /api/v1/stocks/{symbol}/timeline`

`symbol` is `2330` or `2330.TW`; an unknown stock is 404.

Query: `as_of` (date, default today in Taipei; point-in-time: only what this system held by
the end of that day, so a recent announcement has no "after" prices yet), `days` (1-90,
default 60), `limit` (groups returned, 1-200, default 40), `scope` = `all` (default) |
`official` (only groups that have an announcement). A malformed value is 422.

Response (`StockTimeline`, see `domain/timeline.py`). Times are UTC instants, `session`
fields are trading dates, percentages are in percent (1.5 = 1.5%).

| field | meaning |
| --- | --- |
| `symbol`, `name`, `as_of`, `days`, `window_start` | what was asked, the name on the newest session, the first day of the window |
| `data_through` | the newest first-seen time among the items |
| `summary` | `official_events` (重大訊息 in the window), `with_media` (of them, linked to at least one report), `media_first` / `official_first` / `simultaneous` (先見報 / 先公告 / 同時), `clarification` (澄清媒體報導, counted apart), `same_day` (同日), `approximate` (linked groups with an unreliable first time; also counted in the labels), `median_lead_hours` (over groups with a measured lead only: not clarification, not same-day, not approximate; null when none), `media_items`, `unlinked_media` |
| `scope`, `total_groups` | the scope applied and how many groups it holds; `groups` holds the newest `limit` of them |
| `groups[]` | newest first; see below |
| `crowd[]` | `{date, posts}`: PTT 股板 original posts naming the stock per day (replies are not counted; individual posts are never returned) |
| `notes[]` | plain-language caveats to show with the block |

A group (`kind` = `linked` | `official_only` | `media_only`):

| field | meaning |
| --- | --- |
| `official` | the announcement (`kind` `official`), or null for a stand-alone report |
| `media[]` | reports linked to it, or the single stand-alone report; oldest first |
| `first_at`, `session` | the earliest item of the group and the trading session it falls into |
| `label`, `label_text`, `lead_hours` | linked groups only: `media_first` (先見報) / `official_first` (先公告) / `simultaneous` (同時, within one hour either way) / `clarification` (澄清媒體報導: the announcement answers a press report, so the report precedes it by definition) / `same_day` (同日: the only evidence of the report's time is a date equal to the announcement's Taipei date, order unknown, `lead_hours` null); `lead_hours` is the hours by which the first report preceded the announcement (negative: followed it) |
| `approximate` | the first report's time is not reliable: only a date (on another day the lead is counted from the END of that date), or a publisher time more than 36 hours before this system first held the row. Such groups stay out of the median and the market list |
| `price` | `session`, `session_return_pct` and `market_session_pct` (null when that session has no price yet), `closed` (no stock traded that session although later sessions exist: 休市), `before` and `after`: `{stock_pct, market_pct, excess_pct, sessions, expected}` cumulative over the 3 sessions before and 5 after, against the equal-weight mean of every listed stock; `sessions` < `expected` when the data does not reach that far |

An entry (`TimelineEntry`): `key`, `kind` (`official` | `media`), `at` (the time used),
`time_basis` (`announced` = the exchange's announcement time, `published` = the publisher's
time, `first_seen` = the moment this system first held the row, used when the publisher's
time is later than that or the row has no clock time), `first_seen_at`, `session`, `title`,
`source`, `url` (media only), `date_only` and `approximate` (media only), and for an official entry `event_kind` (`material` | `ex_rights`),
`category` and `polarity` from the deterministic event classifier. An `ex_rights` row is the
exchange's schedule: it has no announcement time, is never linked and is not counted.

### `GET /api/v1/market/timeline/media-first`

The most recent announcements whose first linked media report is dated more than a day
before them, newest announcement first. Only groups with a measured lead are listed:
`clarification`, `same_day` and `approximate` groups are not. A report before an
announcement is often a preview of a scheduled event; the list shows timestamps, not leaks.

Query: `as_of` (as above), `days` (1-30, default 30; more is 422), `min_hours` (1-72, default
24; the linking window reaches back 72 hours), `limit` (1-50, default 20), `offset` (default 0).
The linked candidates are computed once per (as_of, days, min_hours) and market-data version
and cached in process (at most 15 minutes); pages read the cache.

Response (`MediaFirstList`): `as_of`, `days`, `min_lead_hours`, `total` (all matches),
`offset`, `limit`, `notes[]` and `rows[]`. Each row: `symbol`, `name`, `official`
(entry), `first_media` (entry), `media_count`, `lead_hours`, and `pre_move`
(`{stock_pct, market_pct, excess_pct, sessions, expected}`: the stock's cumulative return from
the session of the first report up to the session before the announcement's own session;
null when both fall in the same session).

## Data health (資料健康狀態)

Both routes need a signed-in caller (session cookie or API key); there is no admin role.

### `GET /api/v1/data-health`

Per dataset per day what arrived, the current problems and the per-source request records.
Computed from stored data only (one grouped query per table); cached for 60 seconds. The report is always built for 90 days in one cache entry
(concurrent requests rebuild it once); `days` returns the newest slice of it.

Query: `days` (1-90, default 30): how many calendar days ending today (Taipei), oldest
first.

Response:

```json
{
  "as_of": "2026-12-05T15:40:00Z",
  "days": ["2026-11-06", "...", "2026-12-05"],
  "overall": "ok | watch | alert",
  "overall_label": "正常 | 留意 | 異常",
  "summary": "有 3 項資料需要留意。",
  "problems": [
    {
      "key": "ptt_stock", "name": "PTT 股票板（群眾面）", "level": "watch | alert",
      "since": "2026-12-01", "missed": 2,
      "message": "從 12-01 起，連續 2 個應有資料的日子沒有收到"
    }
  ],
  "datasets": [
    {
      "key": "market_prices", "name": "全市場股價日行情", "group": "全市場行情與籌碼",
      "origin": "證交所、櫃買中心",
      "cadence": "daily | every_day | weekly | monthly | quarterly",
      "cadence_note": "每個交易日 19:00 後",
      "level": "ok | watch | alert",
      "latest_date": "2026-12-04",
      "age_sessions": 0, "lag_unit": "session | period", "latest_period": null,
      "disabled": false,
      "missing_run": 0, "missing_since": null,
      "latest_count": 1949, "normal_count": 1962,
      "note": null,
      "days": [
        {"day": "2026-12-04", "status": "complete", "count": 1949}
      ]
    }
  ],
  "sources": [
    {
      "key": "ptt_stock", "name": "PTT 股票板", "mode": "requests | records",
      "cap": 120, "cap_note": "每天請求上限；被擋時暫停 12 小時以上",
      "blocked_now": true, "blocked_until": "2026-12-05T17:50:00Z", "note": null,
      "days": [
        {"day": "2026-12-04", "requests": 33, "blocked": 1, "errors": 0, "records": null}
      ]
    }
  ]
}
```

- `days[].status` is one of `complete`, `partial`, `missing`, `not_expected`, `pending`,
  `disabled` (see the README section for the rules). `disabled`: the collector is switched
  off in the settings; such a dataset has `disabled: true`, level `ok`, is never judged and
  never appears in `problems`. `count` is the number of rows (or successful
  collection records) counted for that day; `0` when none.
- `age_sessions` is how far behind the dataset is, in `lag_unit` (0 = up to date):
  `session` = expected sessions after `latest_date` that were already due; `period` (weekly,
  monthly, quarterly datasets) = periods whose deadline passed without data. For monthly and
  quarterly datasets `latest_date` is the last day of the newest stored period (never a
  future deadline) and `latest_period` names it (`2026-10`, `2026Q3`).
- `inferred_closures`: days of the window inferred to be unscheduled market closures (both
  exchanges and the futures exchange each recorded `empty` for the day after it was over).
- `missing_run` / `missing_since`: the current run of consecutive missing expected days
  (weekends and pending days neither add to it nor end it).
- `sources[].mode`: `requests` means real request counts; `records` means only the number
  of stored collection outcomes per day exists for this source. A figure that is not
  recorded anywhere is `null` (the page shows a dash).
- A source with a request cap that has used it up, and a source that is blocked right now,
  appear in `problems` with level `watch`.

### `GET /api/v1/data-health/status`

The few fields the app header needs, from the same cached report.

```json
{
  "as_of": "2026-12-05T15:40:00Z",
  "overall": "ok | watch | alert",
  "overall_label": "正常 | 留意 | 異常",
  "summary": "...",
  "problem_count": 3,
  "problems": []
}
```

`problems` holds at most the first 8 problems (most serious first).

## Market position (大盤位置)

### `GET /api/v1/market-positions/{market}`

Where a market index stands: `market` is `TW` (TAIEX) or `TWO` (TPEx index); anything else is
422. Query: `as_of` = a date (default today), only closes up to that day are used. Computed
from the official daily closes in `index_daily` (collected from 2019 by the sync worker);
the seeded demo observations are never read.

Percentages are percent (5.0 = 5%). A field is `null` when there is not enough history, and
nothing is computed across a hole of more than 20 days in the stored closes.

| field | meaning |
| --- | --- |
| `latest_date`, `latest_close` | the newest stored session (both `null`: nothing collected yet) |
| `history_sessions` | sessions of unbroken history behind the numbers |
| `high` | highest close of the last 250 sessions: `close`, `date`, `distance_pct` of the latest close from it (0 or negative). `null` below 250 sessions |
| `low_since_high` | lowest close since that high: `close`, `date`, `rebound_pct` from it. `null` when `high` is |
| `averages[]` | one entry each for `window` 20, 60, 120: `value` and the latest close's `distance_pct` from it |
| `phase` | the running zigzag phase (a turn counts after 15% against the running high or low): `direction` `up`/`down`, `start_date`, `start_close`, `change_pct` since then. `null` when the history holds no turn |

### `GET /api/v1/market/options-tilt`

外資選擇權傾向, a tracked indicator that no rule uses. `net` is foreign investors' TXO (call net
open-interest value) − (put net open-interest value), in thousands of NT$; `z` compares it with
its trailing 250 sessions (the day included, sample standard deviation). `state` is `bullish`
when `z > 0`, else `bearish`. The figures of day t come out after its close, so the rule that
follows it trades at the close of t+1 and pays 0.1% per switch.

| field | meaning |
| --- | --- |
| `as_of`, `ready`, `sessions`, `sessions_needed`, `history_start` | newest day with option data and whether 250 sessions exist |
| `latest` | `net_value_ntd_k`, `call_net_value_ntd_k`, `put_net_value_ntd_k`, `z` |
| `state`, `since`, `sessions_in_state`, `switches_past_year` | the current state; `null` while not ready |
| `index_close` | TAIEX close on `as_of` |
| `comparison` | `start`, `end`, `rule` and `buy_and_hold` (`annualized_pct` at 250 sessions a year, `max_drawdown_pct`, `in_market_pct`), price index only |
| `tracking` | the same, counted only from 2027-01-04: `start`, `sessions`, `rule_return_pct`, `buy_and_hold_return_pct`, `in_market_pct`; `null` before the first such session |
| `series[]` | `date`, `z`, `index_close` of the last 250 sessions with a `z` |

## Sector money flow by week (跨週族群資金流向)

### `GET /api/v1/market/sector-flows`

Week-by-week money flow of every industry group, with the persistence measures and the
inflow / outflow ranking behind the "資金流向" block of the market page.

Query: `weeks` = 5 to 26 (default 12; anything else is 422); `as_of` = a date, to see only
what was published by then (point in time, like `/market/sectors`). A week is the trading
sessions of one ISO week. The sessions a week should have come from the trading calendar: a
week is complete only when its last expected session has passed (relative to today, or to
`as_of`) and every expected session has rows from both TWSE and TPEx; otherwise it is
`partial` (still running, or a session's rows are missing). A holiday week is therefore
complete once its last expected session is in; a week with fewer than 3 sessions is `short`.

Ratios are fractions (0.05 = 5%), returns are percent, money is NT$ (net shares times that
day's close, summed), `null` means "not published", never zero.

| field | meaning |
| --- | --- |
| `classification_date` | the industry classification in use (newest `market_industries` stamp); groups use it for every week, also past ones |
| `weeks[]` | one entry per column, oldest first: `week_start` (Monday), `last_session`, `sessions` (with rows), `expected_sessions` (calendar), `partial`, `short`, `market_turnover_value`, `unclassified_share` (turnover share of stocks with no industry, so the groups' shares plus this sum to 1) |
| `groups[]` | one entry per industry group, already ordered by persistence rank (unranked groups last) |
| `groups[].cells[]` | aligned with `weeks`: `stock_count`, `turnover_value`, `turnover_share` (成交比重), `turnover_share_change` (against the week before), `foreign_net_value`, `trust_net_value`, `dealer_net_value`, `total_net_value`, `net_share_of_turnover` (net buying over the turnover of the days it was reported), `return_equal_pct`, `return_weighted_pct` (turnover-weighted), `flow_coverage` (share of the cell's turnover with an institutional report; below 0.95 the net values are `null`, the cell is "unknown") |
| `groups[]` concentration | `top_stock_symbol`, `top_stock_name`, `top_stock_share` (the top stock's share of the sum of the group's stocks' absolute net flows over the complete weeks), `concentrated` (fewer than 3 stocks, or share above 50%) |
| `groups[]` persistence | over complete weeks only: `known_weeks`, `buy_weeks`, `sell_weeks`, `streak` (> 0 buying, < 0 selling, ending at the newest complete week), `cumulative_net_value`, `cumulative_net_share`, `share_change` (turnover share, first to last complete week), `run_up_pct` (compounded weekly return), `score`, `rank`, `signal` (`accumulating` = quietly accumulating, `distributing`, or null) |
| `groups[]` holders | `large_holder_change_pts` (weighted change of the >400-lot holder share, in points; null unless two weekly observations exist), `large_holder_stocks`, `large_holder_top_symbol` / `_name` / `_share` (the stock contributing most to that change and its share of the absolute contributions) |
| `holders` | `weeks_available`, `weeks_needed` (2), `first_date`, `last_date`, `ready`: how much shareholding history exists |
| `inflow_codes`, `outflow_codes` | up to five groups: score, cumulative net value and current streak agree in direction, at least 60% of the known weeks point that way, and the group is not `concentrated` |
| `rules` | the thresholds below, so the page can state them |

Rules (fixed, deterministic): only complete weeks count; a buying week has a positive group
total, a selling week a negative one. A week is unknown (neither, and it neither extends nor
breaks a streak) when `flow_coverage` is below 0.95 or the week is `short`; `score = (buy_weeks - sell_weeks) / known_weeks`,
ranked once `known_weeks >= 4`, ties by `cumulative_net_share`. `accumulating`: buying in at
least 60% of the known weeks, turnover share up from the first to the last complete week, and
`run_up_pct` below 10. `distributing`: selling in at least 60% of the known weeks and
`run_up_pct` of 10 or more. Concentrated groups get no signal. `turnover_share_change` of a
cell is `null` when the group had no rows the week before.

The aggregation runs in SQL (grouped by week and industry); results are cached per data
version like the sector rotation view. `backfill_pending` is true while the market history is
still downloading.

### `GET /api/v1/market/sector-flows/{code}`

Drill-down for one industry group (`code` is the industry code, e.g. `24`). Same `weeks`
and `as_of` query. Returns `weeks`, `group` (the same object as in the overview), `holders`,
`rules`, and `top_buyers[]` / `top_sellers[]`: up to ten stocks by cumulative net
institutional value over the window (`symbol`, `name`, `market`, `close`, `net_value`,
`net_share_of_turnover`, `window_return_pct`, `turnover_value`). An unknown code answers 404
`找不到這個類股`.

## Strategy lab (策略實驗室)

An AI proposes the **rules** of a stock-screening strategy as JSON; a validator checks them; a
fixed program backtests them on the screener history the factor study stored; fixed rules write
the verdict. No model output ever becomes a number or a verdict, a backtest result is never fed
back into a prompt, and nothing here places an order. Signed-in users only (a session cookie):
an API key or an anonymous caller gets **403** on every route, and every run is private to its
owner (someone else's or an unknown id is **404**).

The backtest reads the snapshots stored by the factor study (`screener_panel_days`, one per
sample date, keyed by the id of the study report they belong to). Until the newest report of the
current screener version has all of its dates stored, `panel.available` is `false` and nothing
can be tested.

### `GET /api/v1/strategy-lab/meta`

`LabMeta`: `llm_enabled`, `panel` (`available`, `version`, `as_of`, `first_day`, `sample_dates`),
the `metrics` a strategy may use (`key`, `label`, `group`, `unit`, `kind` number / bool / score,
`description`, `history_from` (date or null), `history_dates` (number; 0 = no usable history yet,
null = not recorded)), the limits (`hold_choices` 5 / 20 / 60, `top_min` 5, `top_max` 50,
`max_filters` 8, `max_goal` 300, `min_history_dates` (`{"5": 7, "20": 22, "60": 62}`)) and fixed
`notes`.

### `POST /api/v1/strategy-lab/proposals`

Body `{"goal": "..."}` (1-300 characters). The model is called with the goal and the metric
catalogue; an invalid answer is fed back once with the reasons. Returns a `StrategyRun`:
`queued` when a valid strategy was accepted, `rejected` (with `errors` and the raw `proposal`,
`attempts` = 2) when it was still invalid. Rules the stored history cannot test are refused the same
way: a metric with no history, or fewer sample dates than the holding period needs
(`limits.min_history_dates`); the reasons go back to the model in the same single correction round.
Counts against the per-user daily LLM quota (the same
one as the other AI routes). Refusals happen before the model is called and use no quota.

### `POST /api/v1/strategy-lab/runs`

Body `{"spec": {...}}`: a strategy written by hand (`name`, `filters`, `sort`, `order`, `top_n`,
`hold_sessions`, `rationale`, and the optional `universe`, `industries` and `market_filter`). No
model call. Returns a `queued` `StrategyRun` (`source` =
`manual`). A strategy using a metric with no history, or fewer sample dates than the holding period
needs (`limits.min_history_dates`), is refused with **422** and the reasons.

`universe` is `all` (default), `tech` (industries 半導體業, 電腦及週邊設備業, 電子零組件業, 光電業,
通信網路業, 其他電子業, 電子通路業, 資訊服務業) or `non_tech` (every other known industry). It
narrows what the list is picked from, not the liquid universe it is compared with; the stored
history has no industry, so today's classification is used for every date.

`industries` is a list of up to 8 official industry names (e.g. `["通信網路業", "半導體業"]`); the
list is picked only from stocks in them, and also within `universe` when that is set. Absent or
empty means no limit. A name not in today's classification, or a list with no overlap with
`universe`, is refused with **422**. It does not apply to the `otherwise` list below.

`market_filter` is `{"kind": "index_above_ma", "window": 20-120 (60), "confirm": 1-10 (3)}`: the
market card's timing rule on the TAIEX closes. It leaves after `confirm` closes in a row below the
`window`-session average and comes back after `confirm` closes in a row above it; in between it
keeps the side it is on (it starts out holding, from the oldest stored close of the newest unbroken
run). Its state is read on every sample date (about weekly): the first date it is out the list is
sold (at the usual next-session close), the first date it is in again that date's list is bought,
and the next change is on the starting week's usual date. Every purchase and sale pays its fee and
tax. The test starts no earlier than the first sample date the average can be worked out; without
index closes, or without one for the newest sample date, the run fails with a message; an older
sample date without its own close keeps the state before it and `result.notes` names it. The `horizons` table only reads the state on the day of purchase.

The rule's version is part of the fingerprint of a strategy with a `market_filter`, so a result of
the older rule (above the average of the liquid-stock series on each of the last `confirm`
sessions) is not returned for a new submission. Those runs stay readable, with
`result.market_rule_version` null; new ones with a `market_filter` have 2.

`market_filter.otherwise` (optional) is a defensive list held instead of cash while the filter
fails: `{filters, sort, order, top_n, universe}`, checked like the main rule. It is renewed on
the usual dates while the filter stays off; its metrics count towards the history the test
needs. `result.latest_defensive_picks` is its list on the newest sample date.

If the user already has a `done` run with the same rules (the fingerprint ignores name and
rationale) computed on the current stored history, that run is returned instead of a new one. A queued or
running run with the same rules is returned too.

### `GET /api/v1/strategy-lab/runs?limit=&offset=`

`StrategyRunList` (`items` newest first, `total`); `limit` 1-50, default 20. Each item has the
status, goal, name, verdict level and headline and the curve's total / excess return.

### `GET /api/v1/strategy-lab/runs/{id}`

A list held for `hold_sessions` can change hands on any of `hold_sessions / 5` weeks. Each is
simulated and listed in `result.offsets`, all measured over the sessions from the day the last
one starts. `result.curve` (return, excess, drawdown, points) and `result.phases` are their
average, and the verdict reads those averages.

`result.phases` splits that window where the market turns 15% from its running high or low:
`{direction, start, end, market_return_pct, strategy_return_pct, excess_pct, strategy_min_pct,
strategy_max_pct}`. The market series is the liquid universe, weighted by market value when at
least 80% of it has one on every sample date and equally otherwise (`result.market_weighting`).
`result.market_timing` (`latest_invested`, and the averages `exits`, `reentries`,
`cash_share`) is set when there is a market filter. Runs stored before these fields existed come back with
`offsets` empty (and `phases` empty, or `periods` / `cash_periods` in `market_timing`).

One `StrategyRun`: `spec` (labels resolved), `result` (horizons, equity curve, latest picks,
`sample_dates` / `first_day` / `last_day` of the period really tested, `history_dates` (sample dates
in the whole stored history), `limited_by` (`{key, label, first_day}` of the metrics that made the
test start later, empty when it covers the whole history), notes), `verdict` (level, headline,
checks, caveats; the check `enough_history` is present only when the test starts late, is not ok
when fewer than 26 sample dates were tested, and then caps the level at `weak`), `tried_before` (distinct strategies the
user had already tried: the more are tried on the same history, the likelier one looks good by
chance), `error` when failed.

### Statuses and error codes

| status | meaning |
| --- | --- |
| `queued` | accepted, waiting for the backtest worker |
| `running` | claimed by the worker (a run stuck for more than 15 minutes is put back once, then failed) |
| `done` | `result` and `verdict` are set |
| `failed` | the backtest could not run; `error` is a plain Chinese reason (history changed or gone, unexpected error) |
| `rejected` | the proposal failed validation twice; `errors` says why, nothing was run |

| code | when |
| --- | --- |
| 403 | API key or anonymous caller |
| 404 | unknown run, or another user's run |
| 409 | the stored history is not ready yet (the factor study has not finished a run for the current screener version) |
| 422 | empty goal, or a manual strategy that fails validation, or rules the stored history cannot test (`detail` is the list of messages) |
| 429 | the daily LLM quota is used up (proposals), more than 3 runs queued or running, or more than 60 new runs in the Taipei day |
| 502 | the model call failed (nothing is stored) |
| 503 | the model is not configured |
