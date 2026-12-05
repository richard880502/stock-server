# API notes

Routes are listed here by feature. Everything is under `/api/v1`; signed-in users only
unless stated otherwise.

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
