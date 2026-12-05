# API notes

Routes are listed here by feature. Everything is under `/api/v1`; signed-in users only
unless stated otherwise.

## Paper trading (模擬交易)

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
