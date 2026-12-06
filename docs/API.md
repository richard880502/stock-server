# REST API notes

Routes are under `/api/v1`. Every route below needs a signed-in caller (session cookie or
API key); there is no admin role. Responses are JSON.

## Data health (資料健康狀態)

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
