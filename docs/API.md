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
| `returns` | `start`, `end`, `account_return_pct` (time-weighted), `benchmark_return_pct` (加權指數), `excess_pct`, `account_drawdown`, `benchmark_drawdown` |
| `points[]` | per trading day: `date`, `equity`, `account_index` (100 at the first point), `benchmark_index` (null where no index close), `net_transfer`, `drawdown_pct` |
| `trades` | closed-trade statistics: `count`, `wins`, `losses`, `flats`, `win_rate`, `avg_win`, `avg_loss`, `avg_win_pct`, `avg_loss_pct`, `payoff_ratio`, `profit_factor` (null without a loss), `expectancy`, `expectancy_pct`, `avg_holding_days`, `total_pnl`, `best`, `worst` |
| `by_origin` | the same statistics for `ai`, `manual` and `mixed` trades |
| `histogram[]` | `{lo, hi, count}` per P&L-percent bucket `[lo, hi)`; `lo`/`hi` null = open end |
| `recent_trades[]` | up to 20 newest closed trades: `symbol`, `opened_on`, `closed_on`, `holding_days`, `cost`, `trading_pnl`, `dividends`, `pnl`, `pnl_pct`, `origin` |
| `insights[]` | `{code, text}` sentences from fixed rules, never from a model |

Drawdown objects: `depth_pct` (<= 0), `peak_date`, `trough_date`, `recovered`,
`recovered_date`, `current_pct`. A series that never fell has depth 0 and null dates.

A closed trade is one holding cycle (zero shares to zero shares) with the paper book's own
realised P&L, fees and transaction tax included, plus dividends received in the cycle.
See the README section "Paper-trading performance report".

### `GET /api/v1/paper/accounts/{account_id}/review`

Daily holdings review of one paper account (每日持股檢視): which holdings need attention
and why. Owner only: signed in with a Google account (API keys and anonymous callers get
403); an account that does not exist, is archived, or belongs to another user answers 404
`找不到這個模擬帳戶`. Read only: it computes everything from stored data, calls no model
and never places or changes an order.

Query: `as_of` (optional date). Without it the review is for the latest stored session and
the book as it is now. With it the review is point-in-time: the fills and dividends up to
that session, that session's official closes, and only events, flags and dividend
announcements published by the end of that date. A date that is not a session (a weekend,
a holiday) reviews the session before it; a date after the newest stored session reviews
the newest. A malformed date is 422.

Response (`HoldingsReview`, see `domain/paper_review.py`). Percentages are in percent
(1.5 = 1.5%), money is NT$.

| field | meaning |
| --- | --- |
| `as_of`, `requested_as_of` | the session reviewed, and the date asked for (null when omitted) |
| `equity`, `cash` | account equity and cash at that point (equity = cash + holdings at the close) |
| `summary` | `positions`, then how many holdings are `action` (需要處理), `watch` (留意), `info` (資訊 only) or `quiet`, and `text`, the one-line summary |
| `positions[]` | most urgent first (then by weight): `symbol`, `name`, `shares`, `lots`, `odd_shares`, `avg_cost`, `close`, `close_date`, `market_value`, `unrealized_pnl`, `unrealized_pct`, `weight_pct`, `opened_on`, `stop_loss`, `take_profit`, `stop_distance_pct`, `target_distance_pct`, `signal`, `severity`, `alerts[]`, `link` |
| `thresholds` | the numbers the rules compare against (band, concentration limits, look-ahead sessions) |
| `notes[]` | what the review could not check, in plain Chinese (for example no conferences) |

`signal` is `{action, score, open_action, open_score}` (the stock's own quantitative
signal now and on the day the holding was opened) or null for a stock without stored
daily history. `stop_loss` / `take_profit` come from the accepted AI proposal the holding
was bought through (null for a manual buy). `stop_distance_pct` is `(stop - close) / close`,
so a stop below the close is negative.

Each alert is `{kind, severity, message, link}`: `severity` is `action` | `watch` | `info`,
`message` one plain sentence, `link` the stock page. Kinds:

| kind | when |
| --- | --- |
| `stop_loss` | close at or below the stop: `action`; within 3% above it: `watch` |
| `take_profit` | close at or above the target: `action`; within 3% below it: `watch` |
| `no_stop` | the holding has no stop price: `info` |
| `signal_turn` | signal is 暫停進場 or fell two categories: `action`; 降低風險 or fell one category since the buy: `watch` |
| `flow_reversal` | the three institutions were net buyers over the 5 sessions up to the buy, and are net sellers over both the last 5 and the last 20 sessions: `watch` |
| `ex_date` | an ex-dividend / ex-rights date within the next 10 sessions: `watch` when within 2 sessions, else `info` |
| `risk_flag` | 處置股: `action`; 注意股: `watch` |
| `concentration` | the holding is at least 30% of equity: `watch`; at least 50%: `action` |

Investor conferences are not reviewed: there is no public structured source for them. See
the README section "Daily holdings review".
