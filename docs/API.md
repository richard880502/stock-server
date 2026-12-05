# API notes

Routes are listed here by feature. Everything is under `/api/v1`; signed-in users only
unless stated otherwise.

## Sector money flow by week (跨週族群資金流向)

### `GET /api/v1/market/sector-flows`

Week-by-week money flow of every industry group, with the persistence measures and the
inflow / outflow ranking behind the "資金流向" block of the market page.

Query: `weeks` = 5 to 26 (default 12; anything else is 422); `as_of` = a date, to see only
what was published by then (point in time, like `/market/sectors`). A week is the trading
sessions of one ISO week; the week still running is `partial`.

Ratios are fractions (0.05 = 5%), returns are percent, money is NT$ (net shares times that
day's close, summed), `null` means "not published", never zero.

| field | meaning |
| --- | --- |
| `weeks[]` | one entry per column, oldest first: `week_start` (Monday), `last_session`, `sessions`, `partial`, `market_turnover_value`, `unclassified_share` (turnover share of stocks with no industry, so the groups' shares plus this sum to 1) |
| `groups[]` | one entry per industry group, already ordered by persistence rank (unranked groups last) |
| `groups[].cells[]` | aligned with `weeks`: `stock_count`, `turnover_value`, `turnover_share` (成交比重), `turnover_share_change` (against the week before), `foreign_net_value`, `trust_net_value`, `dealer_net_value`, `total_net_value`, `net_share_of_turnover` (net buying over the turnover of the days it was reported), `return_equal_pct`, `return_weighted_pct` (turnover-weighted) |
| `groups[]` persistence | over complete weeks only: `known_weeks`, `buy_weeks`, `sell_weeks`, `streak` (> 0 buying, < 0 selling, ending at the newest complete week), `cumulative_net_value`, `cumulative_net_share`, `share_change` (turnover share, first to last complete week), `run_up_pct` (compounded weekly return), `score`, `rank`, `signal` (`accumulating` = quietly accumulating, `distributing`, or null) |
| `groups[]` holders | `large_holder_change_pts` (weighted change of the >400-lot holder share, in points; null unless two weekly observations exist), `large_holder_stocks` |
| `holders` | `weeks_available`, `weeks_needed` (2), `first_date`, `last_date`, `ready`: how much shareholding history exists |
| `inflow_codes`, `outflow_codes` | the five groups with the most persistent buying / selling (score and cumulative net value agree in sign) |
| `rules` | the thresholds below, so the page can state them |

Rules (fixed, deterministic): only complete weeks count; a buying week has a positive group
total, a selling week a negative one; `score = (buy_weeks - sell_weeks) / known_weeks`,
ranked once `known_weeks >= 4`, ties by `cumulative_net_share`. `accumulating`: buying in at
least 60% of the known weeks, turnover share up from the first to the last complete week, and
`run_up_pct` below 10. `distributing`: selling in at least 60% of the known weeks and
`run_up_pct` of 10 or more.

The aggregation runs in SQL (grouped by week and industry); results are cached per data
version like the sector rotation view. `backfill_pending` is true while the market history is
still downloading.

### `GET /api/v1/market/sector-flows/{code}`

Drill-down for one industry group (`code` is the industry code, e.g. `24`). Same `weeks`
and `as_of` query. Returns `weeks`, `group` (the same object as in the overview), `holders`,
`rules`, and `top_buyers[]` / `top_sellers[]`: up to ten stocks by cumulative net
institutional value over the window (`symbol`, `name`, `market`, `close`, `net_value`,
`net_share_of_turnover`, `window_return_pct`, `turnover_value`). An unknown code answers 404.
