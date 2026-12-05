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
