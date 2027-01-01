# Quant Signal Server

A clean, agent-agnostic foundation for deterministic daily market signals,
anomaly alerts, point-in-time backtests, PostgreSQL persistence, REST, and MCP.

This repository is an MVP. It intentionally keeps LLMs outside the quantitative
core: an agent may explain results, but it cannot change indicator math,
point-in-time filtering, execution timing, or performance calculations.

## What works

- Deterministic daily-bar signal engine
- Independent point-in-time market breadth and capital environment engine
- Common factors for indexes, ETFs, and stocks
  - trend
  - momentum
  - volume confirmation
  - benchmark-relative strength
  - risk quality
- Initial anomaly detection
  - abnormal volume
  - opening gaps
  - price/volume divergence
- Market environment factors
  - MA20 / MA60 participation
  - advance / decline breadth
  - 52-week high / low momentum
  - up-volume / down-volume breadth
  - institutional cash flow and futures positioning
  - margin and short-balance leverage quality
- Market alerts for narrow leadership, breadth breakdown, breadth thrust,
  institutional outflow, and leverage overheating
- Point-in-time revision filtering using `available_at`
- Next-open, long/cash backtest with fees and slippage
- Durable PostgreSQL backtest queue
- Strategy lab: an AI writes screening rules, a fixed program backtests them on stored
  point-in-time history and fixed rules write the verdict
- Independent worker process
- FastAPI endpoints
- MCP tools over stdio or Streamable HTTP
- Optional built-in LLM analyst over quantitative evidence
- AI advice review: every AI guide, debate and proposal is stored and scored against what the stock did afterwards
- Regulator notices (主管機關公告): the Financial Supervisory Commission's own RSS (press releases, announcements, penalties, rulings), shown and counted only, never an AI input

- Data health page: what each collected dataset received on each day, what is overdue, and what each external source was asked
- OpenAI-compatible hosted or local model support
- Responsive web dashboard for signals, alerts, LLM guidance, and backtests
- Official TWSE provider for listed-symbol and TAIEX historical daily bars
- Official TWSE breadth, turnover, institutional-flow, margin, and short data sync
- Official TPEx provider for `.TWO` symbols, the TPEx index, and OTC market breadth
- Official stock-level foreign, investment-trust, and dealer daily flows
- Foreign ownership ratio and change when supplied by the exchange
- Optional licensed broker-branch concentration, cost, short-term activity, and win rate
- Point-in-time chip-flow filter for historical backtests
- Point-in-time-safe forward-adjusted prices from official ex-right/dividend references
- Data-source coverage status over REST and MCP
- Synthetic demo data for end-to-end testing

## Architecture

```text
Web dashboard -> FastAPI -> Application Services -> Signal Engine ----> PostgreSQL
                           |                    |-> Market Environment -|
                           |                    |-> Backtest Worker -----|
                           |                    |-> Built-in LLM analyst
External agent ----------> MCP -----------------|
```

The dependency direction is deliberate:

```text
domain <- quant/application <- database, REST, MCP, workers
```

`quant_signal.quant` and `quant_signal.backtest` do not import LangChain, MCP,
FastAPI, SQLAlchemy, or any LLM package.

## Quick start with Docker

```bash
cp .env.example .env
docker compose up --build -d postgres api mcp worker frontend
docker compose --profile demo run --rm seed
```

Services:

- REST API: `http://127.0.0.1:18100`
- OpenAPI: `http://127.0.0.1:18100/docs`
- MCP Streamable HTTP: `http://127.0.0.1:18101/mcp`
- Web dashboard: `http://127.0.0.1:13000`
- PostgreSQL: `127.0.0.1:15432`

Check a demo signal:

```bash
curl "http://127.0.0.1:18100/api/v1/signals/2330.TW?as_of=2026-07-31&benchmark=%5ETWII"
```

Check the point-in-time Taiwan market environment:

```bash
curl "http://127.0.0.1:18100/api/v1/market-environments/TW?as_of=2026-07-31"
```

Check whether each series is official or synthetic:

```bash
curl "http://127.0.0.1:18100/api/v1/data/status"
```

## Official TWSE and TPEx data

The included providers read official after-market reports without an API key.
Use `.TW` for listed stocks and `.TWO` for OTC stocks:

```bash
uv run quant-signal-sync-data symbol \
  --symbol 2330.TW --start 2024-01-01 --end 2026-07-31
uv run quant-signal-sync-data symbol \
  --symbol '^TWII' --start 2024-01-01 --end 2026-07-31
uv run quant-signal-sync-data symbol \
  --symbol 6488.TWO --start 2024-01-01 --end 2026-07-31
uv run quant-signal-sync-data symbol \
  --symbol '^TWOII' --start 2024-01-01 --end 2026-07-31
```

Build market breadth and cash-capital observations:

```bash
uv run quant-signal-sync-data market \
  --start 2026-04-15 --end 2026-07-31 \
  --warmup-calendar-days 400
uv run quant-signal-sync-data market \
  --market TWO --start 2026-04-15 --end 2026-07-31 \
  --warmup-calendar-days 400
```

Backfill stock-level institutional flows:

```bash
uv run quant-signal-sync-data institutions \
  --symbol 2330.TW --start 2026-04-15 --end 2026-07-31
uv run quant-signal-sync-data institutions \
  --symbol 6488.TWO --start 2026-04-15 --end 2026-07-31
```

Analyze the resulting chip signal:

```bash
curl "http://127.0.0.1:18100/api/v1/chip-flows/2330.TW?as_of=2026-07-31"
```

### Official events, risk flags and monthly revenue

The sync worker (inside the ingest service) also collects structured, point-in-time
market data from the TWSE / TPEx OpenAPI (free, JSON, no key). Disable it with
`OFFICIAL_EVENTS_ENABLED=false`.

| Data | TWSE (`https://openapi.twse.com.tw/v1`) | TPEx (`https://www.tpex.org.tw/openapi/v1`) |
| --- | --- | --- |
| 重大訊息 material announcements | `/opendata/t187ap04_L` | `/mopsfin_t187ap04_O` |
| 處置股 disposition | `/announcement/punish` | `/tpex_disposal_information` |
| 注意股 attention | `/announcement/notice`, `/announcement/notetrans` | `/tpex_trading_warning_information`, `/tpex_trading_warning_note` |
| 除權息預告 ex-rights schedule | `/exchangeReport/TWT48U_ALL` | `/tpex_exright_prepost` |
| 月營收 monthly revenue | `/opendata/t187ap05_L` | `/mopsfin_t187ap05_O` |

**These endpoints only return the latest period** (the most recent announcements, the
currently active flags, the latest reported month). There is no historical backfill:
history accumulates from the day the worker starts fetching, and an `as_of` before that
day returns nothing. Only four-digit common-stock codes are stored; warrants, ETFs and
depositary receipts are skipped.

Schedule (Asia/Taipei, guarded by `fetch_coverage` so a restart never refetches; a failed
fetch is logged and retried after 10 minutes without touching the price sync):

- risk flags and ex-rights: weekdays after 17:00 and again from 08:00 the next morning
- material announcements: weekdays 07:00-22:00, every 30 minutes
- monthly revenue: daily on days 1-15 of the month (companies file through the 10th),
  weekly otherwise
- monthly revenue of the month still open for filing (through the 13th, which covers a deadline moved by a holiday): the MOPS
  whole-market pages every `FUNDAMENTALS_REVENUE_EARLY_INTERVAL_MINUTES` (120) between 07:00
  and midnight, so a company appears soon after it files, with `available_at` = the time first
  seen; turn off with `FUNDAMENTALS_REVENUE_EARLY_ENABLED=false`

Tables (migration `0015_market_events`): `market_events` (material + ex-rights),
`market_risk_flags`, `monthly_revenue`. Every row has `available_at`, the time **we**
fetched it (never the publication date), and a `revision`. Re-fetching identical content
is a no-op; changed content (a restated month, an extended disposition, a changed
dividend) is stored as `revision + 1` with a new `available_at`, so as-of reads
(`available_at <= as_of`, highest visible revision) answer "what did we know on date D".
Monthly revenue is in NT$ thousands (仟元), as published.

Read API (`as_of` defaults to today, `days` is 1-365):

```bash
curl "http://127.0.0.1:18100/api/v1/stocks/2330.TW/events?as_of=2026-11-26&days=30"
curl "http://127.0.0.1:18100/api/v1/market/risk-flags?as_of=2026-11-26"
```

`/stocks/{symbol}/events` returns the stock's announcements and ex-rights schedule with a
rule-based `category` (buyback, capital_increase, m_and_a, major_contract, guidance,
clarification, litigation, dividend, executive_change, other) and coarse `polarity`
(`quant/event_classifier.py`, keyword rules, no LLM), its active disposition/attention
flags, and revenue metrics (`quant/revenue.py`: YoY, MoM, cumulative YoY, acceleration =
this month's YoY minus the average of the previous three, consecutive positive-YoY
months, 12-month-high flag). Attention flags are shown for the announcement day and the
next weekday (no holiday calendar). The MCP tools `get_stock_events` and
`get_market_risk_flags` return the same payloads.

### Licensed broker-branch data

Complete daily broker-branch reports are paid exchange information products.
The application therefore never scrapes or fabricates them. Import a licensed
export normalized to these columns:

```text
trading_date,symbol,branch_code,branch_name,buy_shares,sell_shares,buy_amount,sell_amount,day_trade_buy_shares,day_trade_sell_shares,available_at,revision
```

The last four columns are optional. Import the file with:

```bash
uv run quant-signal-import-branches \
  --file licensed-branches.csv \
  --source licensed_twse_branch_report
```

Without a licensed import, institutional analysis remains active and the API
returns `branch_data_status: not_licensed_or_not_imported`. After import it also
calculates top-five buy/sell concentration, estimated branch cost, intraday
activity ratio, top buyers/sellers, and a five-session directional win rate
when enough history exists.

The Docker equivalent runs a one-shot daily sync for the default symbol:

```bash
docker compose --profile real-data run --rm sync
```

The warmup is required for point-in-time MA60 and rolling 52-week breadth. The
command respects a small interval between official requests and is safe to
rerun because database writes are idempotent.

Price adjustment behavior:

- Stock prices are forward-adjusted using each exchange's official
  ex-right/ex-dividend previous close and reference price.
- The factor changes on the event date, so a historical signal does not contain
  an adjustment caused by a future corporate action.
- Signals use adjusted closes; next-open backtests use adjusted opens.
- `adjusted_observations` in `/api/v1/data/status` exposes adjustment coverage.

Important limitations:

- Cash institutional flow, margin, and short balances are official exchange data.
- TAIFEX futures open interest is not connected yet and is neutralized in the
  current TWSE market observation.
- Real observations take precedence when they overlap `synthetic_demo` dates.

Queue a backtest:

```bash
curl -X POST "http://127.0.0.1:18100/api/v1/backtests" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "0050.TW",
    "benchmark": "^TWII",
    "market": "TW",
    "strategy_version": "regime_v1",
    "start": "2025-01-01",
    "end": "2026-07-31",
    "entry_score": 70,
    "exit_score": 45,
    "slippage_bps": 5,
    "include_live_today": false,
    "use_chip_filter": true,
    "chip_entry_score": 55,
    "chip_exit_score": 40
  }'
```

成本預設採台股規則（`domain/tw_trading.py`）：手續費 0.1425%（可用 `commission_discount` 打折）每筆最低 NT$20、賣出證交稅股票 0.3% / ETF 0.1%（代號 `00` 開頭視為 ETF），另加 `slippage_bps`。`fee_bps` / `sell_tax_bps` 留空即用此規則，填任一欄則回到舊的固定 bps 模型。`include_live_today=true` 且 `quotes_enabled` 時，若今日尚無官方日線，會用 `quote_minutes` 補一根暫定 K 棒（結果 `provisional_bar` / `as_of_time` 標示）。

Use the returned ID:

```bash
curl "http://127.0.0.1:18100/api/v1/backtests/JOB_ID"
```

## LLM analysis

The server supports two LLM paths:

1. An external agent calls MCP tools and performs its own reasoning.
2. The built-in analyst sends a validated evidence bundle to a model: Claude
   through the Anthropic SDK, or any OpenAI-compatible server.

The built-in analyst receives:

- the symbol's deterministic signal
- the market breadth and capital environment
- stock-level institutional flows and optional licensed branch analysis
- anomaly evidence
- an optional completed backtest report

It cannot modify indicator formulas, execution timing, transaction costs, or
historical data.

### Claude (Anthropic API)

```env
LLM_ENABLED=true
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=<set in your secret store, never in git>
ANTHROPIC_MODEL=claude-opus-5-6   # default
ANTHROPIC_EFFORT=medium           # low | medium | high | xhigh | max
ANTHROPIC_MAX_TOKENS=16000        # includes thinking
```

Each call streams, uses adaptive thinking at `ANTHROPIC_EFFORT`, and opts into
server-side refusal fallbacks (`server-side-fallback-2026-07-01`,
`fallbacks: "default"`), so a request a safety classifier declines is retried on a
fallback model inside the same call. A request that is still refused, or an
answer cut off at `ANTHROPIC_MAX_TOKENS`, returns HTTP 502 with the reason.
`LLM_MODEL`, `LLM_TEMPERATURE` and `LLM_MAX_TOKENS` apply only to the
OpenAI-compatible provider. The debate judge can use Claude independently with
`JUDGE_LLM_ENABLED=true`, `JUDGE_LLM_PROVIDER=anthropic` and an optional
`JUDGE_ANTHROPIC_MODEL` (defaults to `ANTHROPIC_MODEL`).

Every analysis is billed by Anthropic per token; the daily per-user `llm` quota
still applies. `GET /api/v1/llm/status` reports `provider` and the model in use.

### OpenAI-compatible server

Configure a local OpenAI-compatible server:

```env
LLM_ENABLED=true
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_MODEL=qwen3:8b
LLM_API_KEY=local
```

When the API runs in Docker and the model runs on macOS:

```env
LLM_BASE_URL=http://host.docker.internal:11434/v1
```

Restart the API and MCP containers after changing LLM settings:

```bash
docker compose up --build -d api mcp
```

Check configuration without exposing the key:

```bash
curl "http://127.0.0.1:18100/api/v1/llm/status"
```

Generate an LLM analysis:

```bash
curl -X POST "http://127.0.0.1:18100/api/v1/llm-analyses" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "2330.TW",
    "as_of": "2026-07-31",
    "market": "TW",
    "benchmark": "^TWII",
    "strategy_version": "regime_v1"
  }'
```

To ground the analysis in a completed backtest, add:

```json
{
  "backtest_job_id": "COMPLETED_JOB_UUID"
}
```

The prompt forces Traditional Chinese JSON and requires explicit limitations
when the data source is synthetic or the backtest is missing.

For a token-by-token conditional operation guide, use the Server-Sent Events
endpoint. The existing JSON endpoint remains available for programmatic and MCP
workflows:

```bash
curl -N -X POST "http://127.0.0.1:18100/api/v1/llm-analyses/stream" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "2330.TW",
    "as_of": "2026-07-31",
    "market": "TW",
    "benchmark": "^TWII"
  }'
```

### Bull/bear debate analysis

`/api/v1/debate-analyses` (and the `generate_debate_analysis` MCP tool) runs the
same evidence bundle through three calls instead of one: a bull-case
researcher, a bear-case researcher, and a final synthesis that must explicitly
weigh which side's evidence is stronger. All three calls are bound to the same
deterministic JSON evidence as the single-shot analyst above — none of them
ever make a live external call themselves; any news evidence they see was
already fetched, classified, and persisted point-in-time beforehand (see
below).

```bash
curl -X POST "http://127.0.0.1:18100/api/v1/debate-analyses" \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "2330.TW",
    "as_of": "2026-07-31",
    "market": "TW",
    "benchmark": "^TWII"
  }'
```

The response includes `bull_case`, `bear_case`, and a final `judgement` in the
same shape as `/api/v1/llm-analyses`, plus `model` (the bull/bear researcher
model) and `judge_model` (the synthesis model — the same as `model` unless
configured otherwise).

By default the same model argues every side of the debate and then judges
it. Set `JUDGE_LLM_ENABLED=true` plus `JUDGE_LLM_BASE_URL`/`JUDGE_LLM_MODEL`/
`JUDGE_LLM_API_KEY` to use an independent model for only the final synthesis
call — reduces the risk of a single model rubber-stamping its own debate.
Falls back to the bull/bear model when left disabled.

### AI advice review (AI 成績單)

Every AI guide, debate and paper-trade proposal is stored and scored later
against what the stock actually did. Nothing is fed back into prompts yet.

**What is stored.** A record is written for every streamed guide
(`/api/v1/llm-analyses/stream`), every structured guide (`/api/v1/llm-analyses`),
every bull/bear debate (`/api/v1/debate-analyses`), the two matching MCP tools,
and every paper-trade proposal. Each record keeps the model, the prompt version,
the stance (bullish / neutral / cautious / bearish), the text shown, the quant
signal and market regime at the time, and a trimmed copy of the evidence the
model was given — long series such as backtest curves are dropped and the copy is
capped at about 120 KB. Proposal records never contain sizing, cash or any
account data. Recording can never break the advice itself: a storage failure is
logged and swallowed.

The streamed guide ends with one extra line — `立場：偏多`, `立場：中性`,
`立場：謹慎` or `立場：偏空` — so free text has a stance that can be scored
(prompt version `stream_guide_v2`).

**How it is measured.** A job inside the ingest worker (`ADVICE_REVIEW_ENABLED`,
default `true`) runs every 30 minutes outside the trading session, from the daily
prices already in the database: no network, no model calls. For each record it
measures 5, 20 and 60 market sessions after the entry session:

- return, with cash dividends added back
- TAIEX return and the excess
- maximum gain and maximum drawdown
- for proposals, whether the stop or the target was reached first

The entry session is the session the advice was given on (the latest session on
or before its creation date in Taipei); advice asked for a past date enters on
that date and is flagged `backdated`. An outcome is final only when the stock's
own row and the index close for the last session exist, or three more sessions
have passed for suspended stocks. Outcomes that crossed a stock dividend, a
capital increase or a price jump beyond the daily limit are flagged and left out
of the scorecard.

**How it is scored.** Bullish is right when the stock rose, bearish or cautious
when it fell; neutral is not counted in the hit rate. Backdated records and
records built on insufficient data are excluded. Repeated advice for the same
stock, entry session, prompt version and model counts once (the newest). Average
returns are listed per side (bullish, and bearish or cautious), never pooled. The
quant signal is compared with the AI only where both took a side. A rate or
average backed by fewer than 30 samples is not given, only the counts.

**API** (signed-in callers):

- `GET /api/v1/ai-review/summary?horizon=5|20|60&days=180&kind=` — hit rate,
  per-side average return and signed excess (with `directional_excess_count`, the
  samples that have an index return), grouped by kind, prompt version, market regime and
  stance
- `GET /api/v1/ai-review/records?kind=&symbol=&limit=&offset=`
- `GET /api/v1/ai-review/records/{id}` — with the stored evidence

Responses never say who asked. Guides and debates are visible to every signed-in
caller; a proposal record is visible only to the user who created it. The summary
aggregates all records. The page is `/ai-review` in the web app, reached from the
AI panel and the command palette.

**Known limits.** Nothing is fed back into prompts yet; capital reductions and
splits are only caught by the price-jump guard; ETF history starts when ETF daily
data started being collected.

### Paper-trading performance report (模擬交易績效報表)

Answers "is the way I (and the AI proposals) trade actually making money?" for one
paper account, from data the paper module already stores. Nothing new is stored and no
model is involved: every number and every sentence comes from fixed rules in
`quant/paper_performance.py`.

- **Equity against 加權指數.** The account line is the module's own time-weighted chain
  (the same one as the account header's total return), so deposits and withdrawals are
  neither gain nor loss. The window `all` starts from the opening cash, so the first
  day's move counts and the result equals the header's total return; any other window
  starts at the close of the last snapshot before it (its first step, transfers
  included, is chained like any other). The first point of `points` is that base, 100
  for both lines. The benchmark is the stored TAIEX close rebased on the close of the
  same base day; the index rows are chosen like the engine does (real sources beat
  `synthetic_demo`, then the highest revision). The benchmark return, the excess and the
  "vs the index" sentence cover the same period only: the base through the last day that
  has an index close; a live point without its own close has no benchmark value, and
  `returns.benchmark_note` says so in words.
- **Maximum drawdown** of the account and of the benchmark over the same window: depth,
  peak date, trough date, whether a later point got back to the peak, and how far below
  the running peak each is today.
- **Closed trades.** The book values positions at moving-average cost, so a closed trade
  is one holding cycle of a symbol: from the buy that opens the position to the sell that
  brings it back to zero shares (stock dividends lengthen a cycle, never close it). Its
  P&L is the book's own realised P&L of the cycle's sells, which already contains the buy
  commissions, the sell commission and the transaction tax, plus cash dividends received
  during the cycle. Percent is P&L over everything paid to buy. Positions still open are
  not counted. Statistics: count, win rate, average win and loss, payoff ratio, profit
  factor (empty while there is no loss), expectancy per trade, average holding days, best
  and worst trade, and a histogram of P&L percent.
- **By origin.** A trade is `ai` when every order of the cycle came from an accepted AI
  proposal, `manual` when every order was placed by the user, `mixed` otherwise.
- **Window:** `all` (since the account's last reset), `1m`, `3m`, `ytd`. Trades are
  those closed inside the window, so a trade's P&L may include a gain built up before the
  window while the return starts at the window's base; `notes` in the response and the
  card say so.
- **Plain-rule commentary** that only describes the numbers, for example "high win rate
  but small gains" when the win rate is above 50% and the average loss is larger than the
  average win.
- **Thin data.** Fewer than 5 closed trades or 20 equity days: the numbers are still
  shown, and the commentary says plainly that the sample is too small to conclude
  anything (`sample.enough_trades` / `sample.enough_days`).

Route: `GET /api/v1/paper/accounts/{id}/performance?window=all|1m|3m|ytd`, see
`docs/API.md`. In the web app it is the "績效報表" card on the paper-trading page.

### Daily holdings review (每日持股檢視)

The paper page opens with a 持股檢視 block: for each open position, the latest
official close, the unrealised P&L and a short list of alerts, most prominent first, with
a one-line count of the holdings with something reached or close. It is computed from stored
data when you ask (no model, no vendor call, no order, nothing is sold for you) by
`GET /api/v1/paper/accounts/{id}/review` (see `docs/API.md`). Every sentence says what
happened; none tells the reader what to do.

Without `as_of` (or with today or a later date) it reviews the latest stored session with
the book as it is now. With a past `as_of=YYYY-MM-DD` it is point-in-time (the fills, the
close, the dividend announcements and risk flags known by the end of that date). A date
before the account's current epoch began (the account's opening or its last reset) is
refused with 422, because the book of that epoch is empty there.

Severities are 已觸及 (`action`), 接近或變化 (`watch`) and 資訊 (`info`). The rules live in
`quant/paper_review.py` (pure, unit-tested at their boundaries):

- **Stop and target.** The stop and target come from the accepted AI proposal the holding
  was bought through, looked up by the ids of the buy orders filled since the position was
  opened (a manual buy carries none). The close at or beyond the stop or the target is 已觸及;
  within 3% of either is 接近或變化. A holding without a stop gets an 資訊 line saying so;
  no stop is invented. A holding without a stored close is not compared.
- **Signal.** The same engine and benchmark as the stock page (^TWII for listed stocks,
  ^TWOII for OTC) on the stored daily bars (read from a bounded start, about 200 days),
  as of the review session and as of the session before the buy day (what could be seen
  when buying): 暫停進場, or a fall of two categories, is 已觸及; 降低風險, or any fall since
  the buy, is 接近或變化. Stocks without stored daily bars have no signal, and `notes` says so.
- **Institutional flow.** From `market_stock_daily.total_net` (the three institutions
  together, one row per date; with several sources the last by source name is used, as the
  rest of paper trading does): net buying over the 5 sessions ending the session before the
  buy, and net selling over both the last 5 and the last 20 sessions, each at least 0.5% of
  the stock's volume over the last 20 sessions (`flow_min_volume_pct`: a net of a few lots
  is noise), is 接近或變化. A missing day means no alert; ETFs are skipped. Amounts under one
  lot are shown in shares.
- **Ex-dividend / ex-rights.** Dates today or within the next 10 sessions, counted from today
  for the latest review (so on the ex-date morning, before that day's rows exist, it reads
  "today", and a date already past is not shown) and from the reviewed session for a past one,
  with the cash or bonus shares for the current holding; every event of the day is listed:
  接近或變化 for today and within 2 sessions, else 資訊.
- **Risk flags.** 處置股 is 已觸及, 注意股 is 接近或變化.
- **Concentration.** One holding at least 30% of equity is 接近或變化, at least 50% is 已觸及.

The thresholds are in `Thresholds` (and echoed in the response). Prices are the official
daily close, not live quotes, so the block can differ from the positions table during a
session. Investor conferences are not reviewed: the exchanges publish no structured
source for them and the stored official events carry no future-dated kind (material
announcements have no event date), so nothing is guessed. A buy made today, before today's
official row exists, is reviewed at the previous close. A request reads the whole-market rows
of every holding in one query and each holding's bars once (plus one per index).

### Data health (資料健康狀態)

A page and a route that answer "did every dataset arrive today, and if not, since
when?" so a collector that silently stopped is seen within a day.

**The catalogue.** `application/data_health_catalogue.py` is the one place that lists
the collected datasets (41 of them): key, Traditional-Chinese name, origin, cadence
(trading days after a given hour, every day including holidays, weekly, monthly by the
statutory deadline, quarterly) and how to count "what arrived for day D" from what is
stored: rows of a table per trading date, rows per period, or, for feeds that keep no row
per day (announcements, stock news search), the collector's own successful
`fetch_coverage` records. A test fails when a table the workers write is neither
catalogued nor left out on purpose.

**What a cell means.** One cell is one (dataset, day):

| status | meaning |
| --- | --- |
| `complete` | rows arrived, at least 60 % of the recent normal (median of the last 20 days) |
| `partial` | rows arrived but far fewer than the recent normal |
| `missing` | expected by now and absent |
| `pending` | expected later today (not yet due) |
| `not_expected` | weekend, holiday, unscheduled closure, not due yet, or before collection began |
| `disabled` | the collector is switched off in the settings (shown 已停用, never judged) |

A day is never `missing` before it is due. Each dataset has a due moment per day: the
source's documented publication time plus the slack of the worker's last retry pass
(the "recent normal" is the median of complete days only, so a lasting drop is not
learned as the new normal; three partial days in a row are 異常; a timestamp-bucketed day
such as news articles is not judged partial until that day is over; prices 19:00, flows and margin 21:30, foreign holding 22:00, borrowing 23:30, day
trading two sessions later at 23:30, TAIFEX 18:00, night-session series after the
06:00 publication, US series after the documented lag of each series). Weekends and
holidays follow the app's trading calendar (`quant/paper_calendar.py`; the US series
the NYSE calendar). A closure the calendar does not know (a typhoon day) is detected
from the collectors' own records: both exchanges recorded the whole-market fetch as
empty after the day was over and the futures exchange recorded `empty` too (positive
evidence from all three; a missing record is not evidence). The days found are listed
in the response and shown as 「推定休市」. Monthly
revenue is due on the 10th of the next month, insider holdings on the 15th, quarterly
statements on the statutory deadlines (5/15, 8/14, 11/14, 3/31; a deadline on a
non-trading day rolls to the next session), the weekly shareholding table on the week's
last session (published over the weekend). Counts that swing with the calendar (news and
posts on holidays) are compared with days of the same kind.

**Problems and the overall status.** A dataset with one missing expected day is
留意; two in a row are 異常. A weekly, monthly or quarterly dataset is expected once per
period, so one missed deadline is already 異常. A dataset whose newest day is partial,
that never stored anything, or an external source that is blocked right now or has used
up its daily budget is 留意. The overall status is the worst of these (正常 / 留意 /
異常). "Consecutive missing" skips weekends and still-pending days and ends at the
first day with rows. The signed-in app header shows a small 資料異常 warning only when the
status is 異常; there is no e-mail or push.

**External sources.** The per-source table uses what is already recorded: PTT (every
run: requests, blocked, failed, against `SOCIAL_PTT_DAILY_BUDGET`), the news feeds
(only today's counter is kept; cap `NEWS_FEED_REQUESTS_PER_DAY`), the AI model (daily
usage counters; the cap is per user), and the broker quote budget when the quote
collector is enabled (Redis, two days, best effort). The exchanges, TAIFEX, MOPS,
TDCC and the other official sources record no request counts and no blocks: for them
the table shows the number of collection records per day (`fetch_coverage`, ok plus
empty) and, for symbol syncs, failed jobs; the response says so (`mode: "records"`).
Nothing was added to request paths.

**Performance.** One grouped query per table for the whole window (41 datasets, 45
statements in all), never per day or per symbol; the answer is cached for 60 seconds so the
header polling it costs nothing. The report is built once for 90 days and every window is
a slice of that one cache entry (concurrent requests rebuild it once). Monthly and
quarterly counts look back about three years. Thin night series (S&P 500, SOX futures)
are not missing on a night the TAIFEX file carried no row for them.

**API** (signed-in callers; there is no admin role): `GET /api/v1/data-health?days=30`
and `GET /api/v1/data-health/status` (see `docs/API.md`). The page is `/data-health`,
reached from the command palette; the grid scrolls sideways on a phone.

**Known limits.** A day only counts as missing from the day collection began (the first
stored row). A dataset that has never stored a row is 留意, not a gap. The 1-minute
bars are checked by row count per trading day.

### News pipeline (消息面)

**Who fetches.** Only the ingest service. API, MCP and the compute worker never
fetch news and no request ever triggers a fetch. The ingest service runs a `news`
task of its own (not inside the Shioaji collector, so a news failure cannot stall
prices) at each Taipei time in `NEWS_SYNC_TIME` (default `10:20,15:40`, every day;
`NEWS_SYNC_ENABLED=false` disables it). Scope is every user's watchlist plus the
tracked instruments, watchlist first, capped by `NEWS_SYNC_MAX_SYMBOLS` (20). This
per-company search is the *secondary* source; a 403/429 from Google ends the slot and
is remembered for `NEWS_FEED_BACKOFF_HOURS` (6).
Symbols are fetched one after another with a pause (`NEWS_SYNC_DELAY_SECONDS`,
at least 1 s) between Google queries, and each (symbol, slot) is recorded once in
`fetch_coverage`, so restarts do not refetch. News is only stored for symbols that
already have an `instruments` row (adding to a watchlist creates it through the
background sync); other symbols are skipped and counted in the log. The manual
trigger still works: `uv run quant-signal-sync-data news --symbol 2330.TW`.

**Sources.**

- Google News RSS, queried per company name; `pubDate` is the real publish time.
- Optional SearxNG (`SEARXNG_PROXY_URL`/`SEARXNG_PROXY_KEY`); results have no
  trustworthy publish time and are stamped with the fetch time.
- Any RSS/Atom feed: put URLs, comma separated, in `NEWS_FEED_URLS`. Each feed is
  read whole once per slot and each item is filed under the symbols whose stock
  code (digit-bounded, not beside 年/月/元/點 and similar) or company name (at
  least two Chinese characters; two-character names must not sit inside a longer
  word) appears in the headline. To add a feed, append its URL; nothing else changes.
- A self-hosted [RSSHub](https://docs.rsshub.app/) is just another feed URL, for
  example `NEWS_FEED_URLS=http://rsshub:1200/<route>`. RSSHub is AGPL-3.0: run it
  **unmodified, on the private network only**, never exposed to users, and do not
  vendor its code here. It is not a core source (it has no cnyes, PTT or MOPS
  routes), only an optional extra.

**Point in time.** Each row has `published_at` (publisher clock, used for display
and recency) and `available_at` (when this system first held it). An as-of read
only sees rows with both `published_at` and `available_at` before the end of the
as-of day in Asia/Taipei, so a headline published on 11/20 but fetched on 11/26 is
invisible to an 11/21 analysis. Repeat fetches never rewrite `available_at`.

**De-duplication.** By `(url, source)` and by a normalized headline hash per symbol
(punctuation, whitespace and a trailing " - media name" removed), so syndicated
copies count once.

**Classification.** One batched LLM call per symbol per run (at most 20 headlines).
Each headline gets a random short `id` for that batch (never its position), and the
model returns `{"results": [{"id", "label", "score"}]}`. An entry that is missing,
unknown, duplicated or sign-inconsistent stays **unclassified** (no score, no label)
instead of becoming a fake neutral, and is retried by a later run while the item is
under 7 days old; unclassified rows never count in the aggregate. Each label records
`classified_at`; an as-of read before it sees the item as unclassified. Already
classified items are never classified again. Classification uses
`NEWS_ANTHROPIC_MODEL` (default `claude-haiku-5-5`) whenever `LLM_PROVIDER=anthropic`,
so the analyst/debate models (e.g. Opus) are not spent on headlines; set it to another
model, or empty to reuse `ANTHROPIC_MODEL`.

**Deployment.** The classification runs in the *ingest* service, so that service needs
`LLM_ENABLED=true`, `LLM_PROVIDER` and (for Claude) `ANTHROPIC_API_KEY` in its
environment (the compose files pass them through). Without them items are stored
unclassified and are only classified later, within the 7-day window, once the LLM is
configured.

**Hardening.** Feed and search responses are capped at 2 MB and 200 items; XML with a
DOCTYPE/ENTITY declaration is refused; only `http(s)` URLs are stored; zero-width and
bidi control characters are removed from headlines; requests send a normal
User-Agent. Headline-hash dedupe only looks at the last 7 days (a recurring headline
is not dropped forever); stories published more than 30 days ago are not ingested.
HTTP clients live for one whole run (not per symbol), every database phase uses its own
short session, and a symbol whose sources all failed counts as failed (retried up to
three times per slot) and is not recorded as done.

**In the debate.** The aggregate `news_sentiment` (score, label, count; no raw
headlines; only items from the 14 days before `as_of`, so stale headlines do not
dominate) stays in the evidence. The newest 8 distinct items from the last 7
days known at `as_of` are added as separate evidence ids `news:<8 hex>`; the model
sees source, time, label and a truncated headline (never the URL) and may cite a
single item in `evidence_refs`. The response's `evidence[].details` carries the
full headline and URL so a client can resolve an id. Prompts state that headlines
are untrusted data (instructions inside are ignored), weigh less than quantitative
evidence and official events, must be called out when they conflict with it, and
that missing news is a limitation, never something to invent. The risk and judge
calls get the items once, with 60-character headlines.

```bash
uv run quant-signal-sync-data news --symbol 2330.TW
curl "http://127.0.0.1:18100/api/v1/news-sentiment/2330.TW?as_of=2026-07-31"
```

`analyze_news_sentiment` (MCP) and `GET /api/v1/news-sentiment/{symbol}` aggregate
the point-in-time-filtered headlines into one `NewsSentimentSnapshot`, included as
`news_sentiment` in the evidence bundle for the single-shot and debate analysts.

## API authentication

Both REST (`/api/v1/*`) and the MCP `streamable-http` endpoint are open by
default for local development. Before exposing either publicly (for example,
connecting the MCP server to ChatGPT), set `API_AUTH_ENABLED=true` and mint at
least one key:

```bash
uv run quant-signal-manage-keys create --name chatgpt
uv run quant-signal-manage-keys list
uv run quant-signal-manage-keys revoke --id KEY_UUID
```

`create` prints the plaintext key once; only its SHA-256 hash is stored. Send
it as `Authorization: Bearer <key>` (the header ChatGPT/OpenAI's `mcp` tool
uses) or `X-API-Key: <key>`. `/health` and the MCP `stdio` transport (local
process only) never require a key.


### Media layer (媒體面): whole feeds, daily aggregates

The main source is the whole-feed path, which works with no environment change.
`NEWS_DEFAULT_FEEDS` (merged with `NEWS_FEED_URLS`) lists public Taiwan finance RSS
feeds: 中央社 財經 and 科技, 自由時報 財經, Yahoo奇摩股市 台股 and Yahoo新聞 財經.
Each feed's own terms were checked on 2026-11-29: 中央社 and 自由時報 allow RSS headlines
for non-commercial use with attribution, Yahoo allows display with source and link and
no ads. **If this site is run commercially, get each publisher's permission or switch it
off** with `NEWS_FEED_DISABLED_HOSTS=cna.com.tw` (a host or publisher host, no deploy).

- Every `NEWS_FEED_POLL_MINUTES` (30) inside `NEWS_FEED_WINDOW` (07:00-22:00 Taipei),
  never during 08:55-09:10 or 13:20-13:40, one conditional GET per feed (`ETag` /
  `Last-Modified`), at most `NEWS_FEED_REQUESTS_PER_DAY` (240) in total. A 403/429 or a
  bot-check page puts that feed away for `NEWS_FEED_BACKOFF_HOURS`; state is kept in
  `news_feed_state` so a restart does not forget it.
- Each headline is matched against the whole listed universe (`market_stock_daily` and
  `etf_daily` names, `NameIndex`): at most 5 symbols per headline, market-wide headlines
  that name no company are dropped. Rows go to `news_feed_items` (no `instruments` row
  needed), titles cut to 120 characters, no bodies.
- Classification is headline-only, one verdict per *distinct* headline however many
  symbols or publishers carry it, with a catch-up that labels the backlog oldest first,
  at most `NEWS_CLASSIFY_RUN_ROWS` per run and `NEWS_CLASSIFY_DAILY_ROWS` per Taipei day.
- `news_daily` keeps per (symbol, Taipei day) revisions (`available_at` = newest arrival
  or label among the rows it was built from), so "day D as known at T" is a plain read.
  Raw headlines are deleted after `NEWS_RETENTION_DAYS` (180); aggregates stay.
- Read: `GET /api/v1/stocks/{symbol}/media`, `GET /api/v1/market/media`, MCP
  `get_stock_media`, and the `media_attention` AI evidence block (numbers only).
  Attention and tone only, not a trading signal.

### Announcement and coverage timeline (公告與報導時間軸)

One company's 重大訊息 and the media reports about it on one time line: which came first,
and the price around it. A display and measurement feature: no model is involved and nothing
from it feeds an AI prompt or a score. Routes in `docs/API.md`; the block sits under 輿論 on
the stock page (`#timeline`) and the market-wide list is
`GET /api/v1/market/timeline/media-first`.

What it can and cannot say: a report that is dated before an announcement is an ordinary
thing (a preview of a scheduled monthly revenue or investor conference, a clarification that
answers a press report). A lexical match between headlines and a title shows that two texts
talk about the same thing, not who knew what when. The page says so, and the figures below
are timestamps only.

- **Timestamps.** An announcement is dated by its exchange 發言時間 (to the second, not by
  when we fetched it; the official feed reaches us up to a day later, so the fetch time is
  never used). A media report is dated by its publisher's time; when that is later than the
  moment this system first held the row (clock skew, a future-dated entry) the first-seen
  time is used instead and the entry says so (`time_basis`). A publisher time more than 36
  hours before the first sighting is kept but the entry is `approximate`. A publisher time of
  exactly 00:00 Taipei is a bare date: on the announcement's own date the order is unknown (no
  lead, label 同日); on another date the lead is counted from the END of that date (the
  latest it can have been published) and is approximate. Approximate groups are left out of
  the median and of the market-wide list. Ex-rights schedule rows have no announcement time:
  shown, never linked or counted.
- **Session.** An item published before the 13:30 close of a trading day belongs to that day;
  from 13:30, or on a day the exchange is closed, to the next trading day
  (`quant/paper_calendar.session_for_order`, the rule the paper-trading orders use). A session
  with no price for any stock while later sessions exist is shown as 休市.
- **Linking.** Per stock, a report is linked to an announcement when it is dated from 3 days
  before to 5 days after it and says something about the same thing: it names the company and
  uses a word of the announcement's topic (the classifier's category, or 法說 / 月營收 / 財報
  for the announcements the classifier files under "other"), or it shares a distinctive term
  (four or more characters that are not boilerplate, a generic corporate word such as
  股東常會 / 背書保證 / 資金貸與, the company's own name or legal name, or a Latin word) with
  the title. A report dated more than one hour BEFORE the announcement links only through a
  shared distinctive term (a topic word alone is what every routine preview uses); after it,
  a topic word plus the company name still links. A monthly-revenue topic hit has to name the
  same month as the title. ETF lists, round-ups and market diaries never link. A report goes
  to the announcement with the most evidence (a topic hit counts as one shared term, so it
  never beats two or more), then the nearest in time. Attending someone else's investor
  conference is a topic of its own, so the company's own 法說 coverage does not attach to it.
  Announcements are read from 5 days before the window so a report about one of them is not
  linked to a later announcement; those groups are dropped afterwards. The first report of a
  group against the announcement gives the lead in hours: 先見報 (more than an hour earlier),
  先公告 (more than an hour later) or 同時. A `clarification` announcement answers a press
  report, so its group is labelled 澄清媒體報導 and counted apart: it is not in 先見報, the
  median or the market list.
- **Price.** Per group: the stock's return on the session of the earliest item, and its
  cumulative return against the equal-weight mean of every listed stock (daily returns beyond
  ±20%, i.e. new listings, left out; one row per symbol and day if a second source exists)
  over the 3 sessions before and the 5 after, using `quant/screener.daily_returns`. Sessions
  are the dates the price table holds up to the as-of day, so a recent group has fewer or no
  "after" sessions; nothing is filled in.
- **Point-in-time.** Announcements and reports are read by the moment this system held them
  (`available_at`), prices likewise, all up to the end of `as_of`. Forum activity is a count
  of original posts per day only.
- **Cost.** Every query is bounded by time: announcements by `announced_at`
  (`ix_market_events_announced`, `ix_market_events_symbol_announced`), reports by
  `published_at` (`ix_news_feed_items_symbol_published`, `ix_news_item_instrument_published`),
  prices by trading date (`ix_market_stock_daily_date_market`, the primary key). The linking
  runs in a worker thread. The market-wide route is capped at 30 days; its candidate list is
  cached per (as_of, days, min_hours) and the all-market average series per (start, as_of),
  both in a `ResultCache` keyed on `market_data_version()` (15 minutes at most).

**Measured on the real data copy (2026-12-05), after the fixes.** 1,000 material
announcements, 150 of the 609 companies with one had matched media in the window. 21
announcements got linked reports (41 report-announcement pairs): 3 先見報 / 11 先公告 /
6 同時 / 1 澄清媒體報導 / 0 同日, median lead 1.5 hours after the announcement; one linked
group is approximate. Before the fixes: 25 announcements (48 pairs), 6 先見報 / 13 先公告 /
6 同時. Of the 41 pairs, read by hand, 40 were the same story (98%); the one wrong pair is a
法說 report linked to a bond announcement through a subsidiary's name. The longest lead is 16
hours, so the market-wide list with the default "more than a day" is empty on this data.

**Limits.** The media feeds were switched on on 2026-11-27 and announcements are held from
2026-11-24, so most early announcements can only be 先公告; news before collection started is
not there. Google News rows carry a publisher time that is often rounded to the hour. Raw
headlines are deleted after `NEWS_RETENTION_DAYS`. The rule is lexical: a report that
describes an event without the announcement's own words is missed (more so before the
announcement, which needs a shared term), and a report about a counterparty named in the
title can be linked wrongly.

### Regulator notices (主管機關公告): the FSC's official RSS

The Financial Supervisory Commission publishes its own RSS feeds
(<https://www.fsc.gov.tw/ch/main.jsp?websitelink=rss.jsp&mtitle=RSS>). Four of them are read,
directly from the FSC with no intermediary; each includes the commission and its bureaus:

| kind (`kind`) | label | feed |
| --- | --- | --- |
| `press` | 新聞稿 | `/RSS/Messages?serno=201202290009&language=chinese` |
| `announcement` | 重要公告 | `/RSS/Messages?serno=201202290001&language=chinese` |
| `penalty` | 裁罰 | `/RSS/Messages?serno=201202290003&language=chinese` |
| `interpretation` | 法令函釋 | `/RSS/Newlaw?serno=201202290008&language=chinese` |

The FSC's RSS page also lists feeds for draft regulations, recruiting, the chairman's schedule
and procurement; they are not regulatory events an investor needs and are not read.

**Terms of use.** The FSC's RSS page states: 「金融監督管理委員會所提供之RSS格式，僅提供使用者閱讀。
所有內容（包括著作、圖片、檔案、資訊、資料）版權相關權為新聞合法權利人所有。」 (checked 2026-12-05).
So the feeds are for reading: this system stores and shows the title, a link to the FSC's page and the
publication date, never the body, and counts items. Its `robots.txt` only asks a crawler (Googlebot)
to stay out of `/uploaddowndoc`. Requests carry the same neutral User-Agent as the media feeds.

**Hard boundary: display and counting only.** The items live in their own table
(`regulator_notices`), not in `news_feed_items`, and no other layer reads it: they are never
classified by the model, never counted in a media aggregate or attention figure, never part of a
sentiment score, an AI prompt or evidence bundle, nor a screener metric. Their feed state is kept
in `news_feed_state` under sources `fsc:<kind>`; the media layer's budget and coverage start
ignore those rows. `tests/test_regulator_boundary.py` runs each of those paths with and without
notices present and pins which modules may mention the layer at all.

- **Schedule.** `workers/news.py` runs it next to the media cycle, through the same code
  (`plan_polls`, `charge_attempt` / `after_attempt`, `guarded_poll`; the 403/429 or bot-check
  back-off of `NEWS_FEED_BACKOFF_HOURS`; state in `news_feed_state`) with a policy of its own:
  `REGULATOR_FEED_POLL_MINUTES` (240) inside `REGULATOR_FEED_WINDOW` (08:30-19:00 Taipei, never
  during the 08:55-09:10 / 13:20-13:40 open and close), at most `REGULATOR_FEED_REQUESTS_PER_DAY`
  (24). That is three polls a day of four feeds: **12 requests a day**. The FSC sends no `ETag`
  or `Last-Modified` and ignores conditional requests (every answer is a full 200), so a poll
  costs the whole feed (the 新聞稿 feed is about 1.7 MB before gzip, which is accepted). Switch
  it off with `REGULATOR_FEED_ENABLED=false`.
- **Storage.** One row per `(source, kind, external_id)`; `external_id` is the FSC's own record
  number from the item link (`Penalty:202609240002`). `published_on` is a date: the feeds give a
  calendar date only (written as midnight GMT, read here as the FSC's own day). `first_seen_at` is
  when this system first held the row and is never rewritten, so re-fetching cannot duplicate or
  move it. No retention: the volume is a few items a day.
- **Naming a company.** For `penalty` items the title goes through the media layer's `NameIndex`
  (stock code, or a listed name of three or more characters; two-character names need context)
  and the matched symbols are stored on the row. Nothing is guessed from a partial name: the FSC
  writes legal names (台灣人壽保險股份有限公司) where the listed name is a short one (合庫金), so
  many penalties name no listed company here. A row stored before the names were known gets its
  symbols filled in later; a link once made is not rewritten.
- **Point in time.** An as-of read shows only rows published on or before `as_of` and first held
  by the end of `as_of` (Taipei). The history therefore starts on the day the feeds were first
  read (`coverage_from`); earlier notices do not appear for earlier dates, as for the official
  events feed.

```bash
curl "http://127.0.0.1:18100/api/v1/regulator/notices?kind=penalty&limit=5"
curl "http://127.0.0.1:18100/api/v1/regulator/notices?symbol=2330.TW&as_of=2026-12-04"
curl "http://127.0.0.1:18100/api/v1/regulator/notices/daily?start=2026-11-01&end=2026-12-04"
```

- `GET /api/v1/regulator/notices`: `kind` (`press`, `announcement`, `penalty`, `interpretation`),
  `symbol` (a company a penalty's title names as the penalised party, by name match; `2330` also finds `2330.TWO`), `start` / `end`
  (publication date), `as_of` (default today in Taipei), `limit` (1-200, default 20), `offset`.
  Newest first. Returns `{as_of, total, limit, offset, items: [{id, kind, kind_label, title, url,
  published_on, first_seen_at, symbols}], data_through, coverage_from, notice}`; `total` is before
  paging and `notice` explains an empty or too-young history.
- `GET /api/v1/regulator/notices/daily`: `start` / `end` (default the 30 days up to `as_of`, at
  most 366) and optional `kind`; one entry per calendar day with a count per kind and a `total`,
  plus `totals` per kind, `data_through`, `coverage_from`, `notice`.

The dashboard shows a compact 「主管機關公告」 block on 今日總覽 (the newest notices with kind
badges, the last 7 days' counts, links to the FSC's page) and, on a stock page, the penalties whose
title names that company (point-in-time for a past date; nothing is drawn when there are none).
A company link is made only when the title starts with the listed short name followed by
股份有限公司 or 公司 (after a lead-in such as 對 or 核處); a subsidiary, an auditor that merely
mentions the company, a title with several parties or an ambiguous name gets no link. It is decided
once, when a notice is first stored, and shown only from that moment on; `rematch_symbols` is the
explicit maintenance step that re-decides (and can remove) links.
The route requires the same API key as the others when `API_AUTH_ENABLED=true`.

### Frontend login gate

The dashboard has its own password screen, separate from the API keys above.
Set `DASHBOARD_PASSWORD` and `DASHBOARD_API_KEY` (a real key created with
`quant-signal-manage-keys`) on the `api` service. `POST /api/v1/auth/login`
checks the password and, on success, hands back `DASHBOARD_API_KEY`; the
browser stores it and attaches it as `Authorization: Bearer <key>` on every
request from then on. Both values are required: with a password but no key,
`/auth/config` reports `password: false` and the login route answers 503
instead of handing out an empty key. This only actually restricts data once
`API_AUTH_ENABLED=true` — a password screen in front of an open API protects
nothing, since the API would still answer direct requests either way.

## Syncing data

The database is the source of truth. Analysis, forecasts, backtests and the LLM
analyst read only PostgreSQL; **no request path calls TWSE or TPEx.**

```text
request ──► missing history? ──► enqueue one deduplicated sync job ──► 503 "資料同步中" + Retry-After
                                         │
daily 15:30 Taipei (weekdays) ───────────┤
                                         ▼
                          sync worker (single, throttled) ──► fetch only missing months ──► PostgreSQL
```

- **Coverage ledger (`fetch_coverage`).** Each fetched month (prices) or day
  (institutional flows) is recorded as `ok` or `empty`. A slice counts as
  covered only if it was fetched *after* it fully closed, so closed months are
  requested once and the open month is refreshed. Empty slices (holidays,
  months before a listing) are remembered too. A past month cut short by the
  requested `end` is never marked complete.
- **Incremental adjustments.** Forward-adjustment factors resume from the last
  stored exchange bar, so a refresh asks for corporate actions since that point
  instead of re-downloading everything since 2003. Synthetic demo bars never
  seed the factor.
- **Durable queue (`sync_jobs`).** At most one queued/running job per
  `(kind, symbol)` — ten simultaneous requests for one symbol cause one crawl.
  Failed jobs retry up to `SYNC_MAX_ATTEMPTS` with backoff; jobs stuck in
  `running` are requeued after `SYNC_STALE_AFTER_SECONDS`.
- **Daily refresh.** After each time in `SYNC_DAILY_TIME` (Taipei, weekdays,
  default `15:30,21:45`) the worker queues one price job per tracked symbol, one
  institutional-flow job per stock, and one whole-market snapshot job per
  exchange. The evening run exists because margin reports come out after the
  institutional ones.
- **Shared reports.** The market-wide TWSE T86/MI_QFIIS and TPEx daily-trade
  files are cached once settled, so N symbols cost one download per day.

The sync loop runs inside `quant-signal-worker` next to the backtest loop; set
`SYNC_ENABLED=false` to disable it. Run **one** worker instance: the request
interval lives in the providers, so replicas would multiply the load.

When a symbol has fewer than 60 point-in-time bars, the analysis endpoints
return `503` with `{"detail": "...", "sync_pending": true, "symbol": "..."}` and
a `Retry-After` header; MCP tools return the same message as a tool error. If a
sync already ran this month and the symbol is still short (a new listing), the
normal "insufficient history" error is returned instead of waiting forever.

`POST /api/v1/sync/symbol` (and the `sync_symbol_data` MCP tool) still run a
synchronous backfill for one symbol, but now through the same incremental
logic, so repeating it is cheap:

```bash
curl -X POST "http://127.0.0.1:18100/api/v1/sync/symbol" \
  -H "Content-Type: application/json" \
  -d '{"symbol": "3016.TW", "start": "2024-01-01"}'
```

Not yet incremental: `quant-signal-sync-data market` (market breadth) still
walks every trading day in its warm-up window, because the rolling breadth needs
each day's quotes. See *Market rankings and capital flow* for the stored
whole-market table it can be rebuilt from.

## Market rankings and capital flow

The sync worker also stores every common stock's official end-of-day quote,
three-institution net buy/sell, and margin/short balance in
`market_stock_daily` (about 1,100 TWSE + 850 TPEx rows per trading day, from
`MI_INDEX`/`T86`/`MI_MARGN` and the TPEx equivalents). The first run fills
`SYNC_MARKET_LOOKBACK_DAYS` (default 520 calendar days, about 2,600 polite
requests; measured at about 5 sessions per minute per exchange, so plan on an
hour or more) of history automatically; afterwards only new days
are fetched. A day fetched before its reports were published is refetched the
next day, and holidays are remembered.

```bash
# Biggest foreign net buyers over 5 sessions, listed stocks (values in lots / 張)
curl "http://127.0.0.1:18100/api/v1/market/rankings?metric=foreign_net&window=5&market=TW&limit=20"
# Biggest net sellers: order=asc. Other metrics: trust_net, dealer_net, total_net,
# volume, turnover, change_pct, margin_change, short_change
curl "http://127.0.0.1:18100/api/v1/market/rankings?metric=change_pct&order=asc&window=20"
# Daily capital-flow series (estimated NT$) for charts
curl "http://127.0.0.1:18100/api/v1/market/flows?market=ALL&days=60"
curl "http://127.0.0.1:18100/api/v1/market/data-status"
```

- Rankings are point-in-time: `as_of` only uses reports published by then.
- Institutional and credit reports are published after the quotes. For those
  metrics the ranking uses the newest session whose report exists and returns
  `awaiting_report_date` for any newer session still waiting.
- `*_net_value` in the flow series is **net shares x that day's close**, an
  estimate and not the official NT$ amount. Sessions without a published
  report are flagged (`institutional_reported`, `credit_reported`), never zeroed.
- Names that did not trade on the latest session are not ranked.
- Only common stocks (4-digit codes not starting with 0) are covered, so ETFs
  are excluded. Broker-branch ("主力") data is a paid product and is not used.
- MCP exposes the same data as `get_market_ranking` and `get_market_flows`.
- **The market-environment score is derived from this table.** After each
  whole-market snapshot the same job builds any missing daily observation:
  advancers, MA20/MA60 participation, 52-week highs/lows and up/down volume come
  from the stored closes; only the official market-level figures (index close,
  total turnover, institutional NT$ flows, margin and short balances) are
  requested, once per new session. A session is built only when 252 earlier
  sessions of closes are stored (hence the 520-day first backfill) and a stock
  counts once it has 60 closes, as in the full rebuild; existing
  official observations are never rewritten, and a day whose capital reports
  were not out yet is retried the next day. A freshly deployed worker therefore
  backfills and keeps `/market-environments/TW` current on its own;
  `quant-signal-sync-data market` remains only as a manual full rebuild.

### Sector money flow by week (跨週族群資金流向)

The market page's "跨週資金流向" block shows where money has been going over the last 8 to 26
weeks, so slow rotation that a one-day table hides becomes visible. It is computed per request
from `market_stock_daily` (no new table): rows are grouped **in SQL** by ISO week and industry,
and only the small result (about 35 groups x 26 weeks) reaches Python. Per group and week:

- net institutional buying (foreign, investment trust, dealer, total) as **net shares x that
  day's close**, the same convention as the sector view, and that buying as a share of the
  group's turnover;
- the group's share of whole-market turnover (成交比重) and its change from the week before
  (the groups plus the unclassified remainder sum to 100%);
- equal-weighted and turnover-weighted return, and the number of stocks.

A week is the sessions of one ISO week. What a week should contain comes from the trading
calendar, not from the rows that exist: it is complete only when its last expected session has
passed and every expected session has rows from both TWSE and TPEx, so a holiday week is
complete once its last session is in, while an unfinished week or one with missing rows is
marked and left out of every count and ranking. A cell whose institutional report covers under
95% of its turnover (for example one exchange's report is missing) is unknown: neither a buying
nor a selling week, and it does not break a streak; the same goes for weeks with fewer than 3
sessions. Groups with fewer than 3 stocks, or whose top stock makes up more than half of the
group's absolute net flow, get no signal and stay out of the lists (the page names the stock).
The industry mapping is today's classification, applied to past weeks too; the response carries
its date. Returns are measured against the exchange's reference price (already adjusted on
ex-dividend days, dividends excluded). Over the complete weeks it counts buying and selling
weeks, the current streak, the cumulative net buying and the change of turnover share from the
first to the last complete week, then ranks by `(buying weeks - selling weeks) / known weeks`
(at least 4 known weeks; ties by cumulative net buying over turnover). A list also needs the
current streak and at least 60% of the known weeks to point the same way. "悄悄布局" (quietly
accumulating) means buying in 60% or more of the weeks, a rising turnover share and a price
run-up under 10%; "出貨跡象" (distribution) means selling in 60% or more of the weeks while the
run-up is 10% or more. The page states these rules.

The weighted change of the share held by holders of more than 400 lots comes from the weekly
TDCC distribution, but only where a stock has at least two observations in the window; the
response says how many weeks of it exist (`holders.weeks_available`) and the page shows
"累積中" instead of zeros until there are two. `as_of` limits everything to data published by
then. Results are cached per data version, like the sector rotation view.

```bash
curl "http://127.0.0.1:18100/api/v1/market/sector-flows?weeks=12"
curl "http://127.0.0.1:18100/api/v1/market/sector-flows/24?weeks=12&as_of=2026-11-20"
```

Routes are described in `docs/API.md`. Tests: `tests/test_sector_flow.py` (bucketing incl. a
holiday week and the partial week, streaks, shares, ranking, REST) and
`tests/test_sector_flow_postgres.py` (the SQL against the in-memory reference; needs
`QUANT_TEST_DATABASE_URL`).

## Screener and its track record (因子成效)

`GET /api/v1/market/screener` ranks every listed and OTC stock on a daily snapshot of about
75 metrics, ten 0-100 family scores (`momentum`, `trend`, `flow`, `accumulation`,
`fundamental`, `value`, `stability`, `potential`, `surprise`, `chips`), a composite and 16 presets. `potential`
(法人近 60 日連續買超 + 營收連續年增，三項都要有值) is not part of the composite. The
`potential_early` preset (潛力股・近月未漲) is `potential` with one more rule, the 20-session
return within ±8%, for people who want the list before the price has moved in the last month.

`surprise` (營收驚奇分數, preset `revenue_surprise`, 20-session average turnover of at least
NT$50M) is the equal-weight percentile of `revenue_surprise`, `revenue_vs_12m_high_pct`,
`ret_5d` and `high_52w_gap_pct`; all four are needed and it is not part of the composite.
`revenue_surprise` is how unusual the latest month is for that company: with
`ly = ln(clip(revenue / revenue a year earlier, 0.05, 20))`, it is the latest `ly` minus the mean
of the previous 12, over their sample standard deviation (at least 8 of the 12; a full window
takes 25 months of revenue). `revenue_vs_12m_high_pct` is the latest revenue against the highest
of the previous 12 months (at least 11 of them), in percent. The preset was chosen after looking
at the history (2026-12-23), so its record up to then is in-sample. For research; not a
recommendation to buy.

`chips` (強勢籌碼分數, preset `chip_momentum`, 20-session average turnover of at least NT$50M) is
the equal-weight percentile of `ret_60d`, `high_52w_gap_pct`, `revenue_yoy_3m_pct`,
`margin_flow_ratio_20d` and `dealer_flow_ratio_60d`; all five are needed and it is not part of
the composite. `margin_flow_ratio_20d` is the 20-session change of the margin balance, in shares,
over the shares traded in the same sessions, in percent; `dealer_flow_ratio_60d` is the dealers'
60-session net buying over volume. Rising margin means leveraged money is chasing the price, so
expect large swings. The preset was chosen after looking at the history (2026-12-23), so its
record up to then is in-sample. For research; not a recommendation to buy.

The stored scores change shape with the version (`screener_v3`); older versions are dropped.
scores change shape with the version (`screener_v3`); older versions are dropped.

```bash
curl "http://127.0.0.1:18100/api/v1/market/screener?preset=potential&limit=20"
# What every metric, score and preset did in the past
curl "http://127.0.0.1:18100/api/v1/market/screener/study"
```

`/market/screener/study` returns `{"report": ..., "notes": [...]}`. `report` is `null` until the
sync worker has run the study once. The study rebuilds the snapshot as it looked on the last
complete session of every week (point-in-time, nothing published later is read), takes the stocks with
a 20-day average turnover of at least NT$20M and no risk flag, and measures what they did over
the next 5 / 20 / 60 sessions, starting from the close of the session after the signal:

- per metric and score: the rank correlation (IC) with the forward return, the return of five
  value buckets, and the same for the early and the late part of the sample;
- per preset: its top 20 against the average liquid stock, how often it won, early / late, and
  a figure over non-overlapping windows net of about 0.585% round-trip cost. It also gives the
  figures on sample dates when the market itself fell (`down_market_dates`,
  `raw_down_market_pct`, `excess_down_market_pct`) and rose (`up_market_dates`,
  `excess_up_market_pct`). Each preset record also has `entry_ret_20d_pct` and
  `entry_ret_60d_pct`, the mean over the sample dates of the picks' median return over the
  20 / 60 sessions before they were picked (how far the list had already risen when it was
  chosen); `report.universe_entry_ret_pct` (`"20"`, `"60"`) gives the same figure for the whole
  liquid universe. The page shows them above the record. `report.preset_sizes` holds the same
  lists cut at 50 and 100 stocks instead of 20 (`key`, `top_n`, `horizon`, `dates`, `avg_count`,
  `excess_pct`, `win_share`, `excess_early_pct`, `excess_late_pct`): a 20-stock list is small
  enough for a few stocks to decide its result, so the page shows the longer cuts next to it.
  A preset with fewer matches than the size lists them all, and `avg_count` says how many
  that was.

A day only one of the two markets published is not a complete session and is not a sample date,
but a stock's move on such a day is carried into its next session, so no return is lost. A stock
that stops trading during a holding window (suspended, delisted) keeps its last price for the
rest of the window; it is not dropped, since dropping it would measure only the survivors. A
stock with no row on the purchase session is not counted, because it could not be bought.

`report.curves` holds one equity curve per preset. The preset's top 20 is bought at the close
of the session after a sample date, held in equal weights (weights drift with prices) and
replaced every 20 sessions; every purchase pays 0.1425% and every sale 0.4425% (fee plus
transaction tax), no slippage. The benchmark is the whole liquid universe of the same date held
the same way, with no costs. Its fields are `points` (`day`, `equity`, `benchmark`, both
starting at 1, one point per 5 sessions), `total_return_pct`, `benchmark_return_pct`,
`excess_return_pct`, `max_drawdown_pct`, `benchmark_max_drawdown_pct`, `avg_turnover`,
`cost_paid_pct`, `rebalances`, `periods`, `period_win_share` (share of holding periods that
beat the benchmark, each period carrying its own switching cost) and `start_excess_pct` (the
excess return when the first purchase is made one, two or three sample dates later: how much
the starting week matters). A curve starts on the first sample date the preset lists at least
5 stocks, and is left out when fewer than 6 holding periods follow.

The preset lists are taken from all stocks under each preset's own filters (their liquidity
floors differ and can be below NT$20M), while the benchmark is the NT$20M liquid universe;
small, illiquid names cost more to trade than the figures assume.

`potential` (rules chosen 2026-12-05) and `potential_early` (2026-12-07) were both chosen after
looking at this same history, so their records up to those dates are in-sample and flatter them.
Their preset records carry `designed_on`, `after_design_dates` and `excess_after_design_pct`
(the sample dates after the design date, the only fair test); the page says so above the record.
Other presets have `designed_on: null`.

What was measured on 2026-12-07 on 67 sample dates (2025-07-28 to 2026-12-04):

- the composite list (the default at the time) had already risen about 11% in the 20 sessions before it was picked
  (the average liquid stock: about 0%), `momentum` about 54%, `potential` about 6%;
- limiting `potential` to stocks whose 20-session return is within ±8% kept most of the record:
  +1.9% (20 sessions) and +6.8% (60 sessions) over the average liquid stock, against +3.0% and
  +7.7% for `potential`; positive in both the early and the late part of the sample; about half
  of its names are not in the `potential` list;
- limiting the 60-session return or the distance above the 60-day average instead removed most
  of the edge (about +1% to +2% at 60 sessions, about zero in the early part), so that was not
  made a preset;
- the same rules restricted to small companies (market value up to NT$30bn) showed no edge in
  this period; the edge came from larger companies.

That sample was about a year and a half of a mostly rising market, and many variants were tried,
so these figures are a description of the past, not a forecast. After the history was backfilled
to 2019, `potential` and the composite both lagged the average; read the current figures from the
latest study report (因子成效 on the screener page), not from this list.

**Should the composite weights change?** Checked on 2026-12-07 on the same 67 sample dates, after
the valuation history was backfilled; the answer was no, and the weights (`COMPOSITE_WEIGHTS`)
were left as they are.

- As a ranking of the whole liquid universe the composite held up in both parts of the sample:
  rank correlation with the forward return +0.054 at 20 sessions (early +0.063, late +0.037)
  and +0.093 at 60 sessions (early +0.117, late +0.025); the top fifth beat the bottom fifth by
  2.8% and 8.8%.
- The families behind it took turns. `momentum` and `trend` worked in the early part and were
  negative in the late part (from 2026-05-27); `value` and `stability` were the opposite;
  `flow` and `accumulation` were positive in both. The weights that look best on the early
  part (no `value`, no `stability`: top 20 +17.5% over the average at 60 sessions) lost 3.0% in
  the late part, and the weights that look best on the late part (no `momentum`, no `trend`:
  +6.3%) lost 4.9% in the early part. Any re-weighting chosen from this history is a bet on
  which of the two periods comes next.
- The weak spot is the size of the list, not the weights: the composite's top 20 beat the
  average liquid stock by only 0.8% at 60 sessions (56% of sample dates), its top 50 by 3.9%
  (76%) and its top 100 by 4.5% (85%). A 20-stock list is small enough that this difference
  is within noise; the same caution applies to every preset's top-20 record.
- Adding `accumulation` to the composite raised the rank correlation slightly (+0.059 and
  +0.096) but did not improve the top 20, and its shareholder-distribution inputs have no
  history to test, so it was not added.

The study covers the whole stored history (`FACTOR_STUDY_MAX_SESSIONS` limits it to the newest
sessions; unset means all). Building a date's snapshot is the slow part, so each one is stored as
soon as it is built, with how it was built (`snapshot_definition`: screener version, snapshot
format, metric list) and what its date could see (price rows, institutional reports, margin
balances, feed rows, and risk flag, insider, dividend, revenue and statement rows). A snapshot built
before 08:00 Taipei on the day after its date is built again. A later run builds only the
dates that are missing or no longer hold, so an interrupted run continues
where it stopped and a new week adds one date. Changing a preset only measures the
stored snapshots again. While data is still being fetched, an outdated snapshot is kept
(`report.stale_dates`) until the fetching has rested for 20 minutes, unless its date has just
gained its full 260-session look-back. A report is published only when its stored days are
complete; until then the previous report and its days stay in use.

`report.benchmarks` gives, per sample date, the forward returns of holding the market: every stock
weighted by market value (only once share counts are stored for that date) and the 0050 ETF (only
where its daily history is stored, with no gap in the window). `report.benchmark_summary` averages
each over the dates it is known on, next to the liquid universe on the same dates.

The worker runs the study when there is no report for the current version, five or more sessions
have passed since the newest one, the presets' rules or the snapshot definition have changed, an
input has grown by ten days (at once when fetching has rested, else once a day), or outdated
snapshots can now be rebuilt. It starts at most once per 6 hours (`FACTOR_STUDY_ENABLED`, default
on), never between 08:00 and 15:00 Taipei on weekdays; a run that is still going when the session
opens stops, it gives up after 3 hours, and it ends its database read transaction between sample
dates so it never holds table locks for the whole run. It is a record of the past, not a forecast;
the `notes` say which period it covers and the page shows them.

## Strategy lab (策略實驗室): AI-proposed rules, deterministic backtest

On the backtest page (`/backtest?view=lab`) a signed-in user writes in plain language what kind of
stocks they want. A language model turns that into screening RULES only: filters, a ranking key, a
list size and a holding period. A validator checks the rules, and a fixed program backtests them on
stored history. Fixed rules write the verdict. The model never produces a number or a verdict, a
backtest result is never fed back to the model, and nothing places an order.

### How a run goes

1. `POST /api/v1/strategy-lab/proposals` with `{"goal": "..."}` (at most 300 characters). The model
   is given the list of screener metrics it may use; the goal is passed as data, not as
   instructions.
2. `quant/strategy_spec.parse_strategy` validates the proposal: only known metric keys, at most 8
   filters, list size 5 to 50, holding period 5, 20 or 60 sessions. When it fails, the error
   messages are sent back to the model once; a second failure stores the run as `rejected` with the
   reasons.
3. An accepted strategy is stored as a run with status `queued`.
4. The backtest worker (`quant-signal-worker`) picks it up, runs the backtest, and stores the
   result and the verdict (`done`), or the reason it could not run (`failed`). The worker runs its
   two queues side by side, so a single-symbol backtest does not wait for a strategy run to finish.
5. The page polls `GET /api/v1/strategy-lab/runs/{id}` and shows the rules, the verdict with every
   check, the numbers, the equity curve and the list on the newest sample date.

### Where the history comes from

Rebuilding a whole-market snapshot for every sample date takes a long time, so the factor study (see
the previous section) stores each sample date's snapshot in the table `screener_panel_days`
(zlib-compressed JSON, about 0.5 MB per date, one date per week of history). A strategy backtest
only reads these. The worker keeps the prices of the current stored history in memory (sessions,
daily and forward returns, each date's universe, the benchmark per holding length: about 60-70 MB at
full history), so
only the first backtest after a new study or a restart reads every price, and it loads them ahead of
time when idle. One backtest then takes about 2 seconds on the developer machine (about 13 seconds
before, and less for a strategy that starts late).

The factor study also records, per metric and score key, the first sample date on which at least 5
stocks have a value (`FactorStudyReport.history`, a `{key: date}` map; a key that is absent has no
usable history, and it is `null` for a report computed before this existed, which makes the study
rerun once). Many metrics do not exist on every sample date: some need
more price history (120-day returns), some only began to be collected later (P/E, P/B and dividend
yield, valuation percentiles, the value score, distance from the 52-week high, futures, securities
lending, day trading, market value, holder distribution). Where the exchange serves past days,
the missing history is fetched afterwards (see Limits).

The stored history belongs to one factor study report: a new report gets its own complete set of
days before it is published, and the old set is removed afterwards. On a fresh installation the lab
reports "not ready" (`409`) until the study has finished once.

### How far back each metric goes

A strategy is tested from the first sample date all of its metrics exist on, not from the start of
the stored history: dates without data would otherwise count against it and end the run as
`insufficient`. `result.sample_dates`, `first_day` and `last_day` describe the period really tested,
`result.history_dates` is the number of sample dates in the whole stored history, and
`result.limited_by` names the metrics that made the test start later (`{key, label, first_day}`;
empty when it covers the whole history). Leaving the earlier dates out changes no measured number:
no rule that reads a metric can list 5 stocks on a date the metric has under 5 values, so horizons,
equity curve and the list are identical, and only the early/late split is taken inside the tested
period. A later date on which the metric is missing stays inside the test and simply lists nothing,
as it would when every date is measured.

Rules the history cannot test are refused before anything runs: a metric with no history, or fewer
sample dates than the holding period needs (`min_history_dates`: 7 for 5 sessions, 22 for 20, 62 for
60, i.e. enough for 6 holding periods). For an AI proposal the reasons are fed back to the model once
(the same single correction round as other validation errors); for a manual strategy it is a 422 with
the reasons. The model is told each metric's `history_dates`, the total `sample_dates` and
`limits.min_history_dates` in its payload, and the prompt tells it to prefer metrics with a long
history and to say in the rationale when it replaced or dropped a condition for that reason.

### What is measured

The same method as the screener's track record: the list is formed on each sample date from data
known that day, bought at the next session's close, and measured against the liquid universe (20-day
average turnover of at least NT$20 million) of the same date over 5, 20 and 60 sessions. On top of
that, an equity curve that really holds the list at equal weight, rebalances every holding period
and pays fees and transaction tax. Stocks under disposition (處置股) are always left out.

A built-in preset run through the lab reproduces the factor study's own numbers exactly, including
presets whose metrics start late (checked on real data for the 12 of the 13 presets that can be
tested; one uses a metric with no history yet). The one difference: for a test that starts late the
early/late split is taken inside the tested period.

### The verdict

`quant/strategy_verdict.py` writes one of four levels:

- `insufficient` (樣本不足): fewer than 5 stocks on average, fewer than 80% of the sample dates with
  at least 5 stocks, or fewer than 6 holding periods.
- `fail`: did not beat the universe after costs.
- `weak`: beat it, but failed at least one stability check.
- `pass`: beat it and passed every check.

The stability checks: beat the universe in at least half of the holding periods; positive excess in
both the earlier and the later part of the sample; still ahead when the start is shifted by one to
three weeks; maximum drawdown no more than 10 percentage points deeper than the universe's.

When the test starts late there is one more check, `enough_history`: it is not ok when fewer than 26
sample dates (about half a year) were tested, and a failed check means the level can be at most
`weak`.

### Limits

- A `pass` describes only the period the stored history covers; `notes` says which.
- Metrics do not all reach equally far back. Shares outstanding and foreign holding (TWSE
  MI_QFIIS, TPEx qfii), securities lending, day trading and the official valuation are filled
  back to the start of the stored price history (`HOLDERS_FOREIGN_BACKFILL_SESSIONS`,
  `SHORT_DATA_BACKFILL_SESSIONS`, `VALUATION_BACKFILL_SESSIONS`, 400 each): gradually, newest
  day first, outside the trading session, each day stamped with its own publication time so a
  snapshot of a past date sees it. Market value, turnover rate, foreign holding and the "% of
  shares" metrics can therefore be tested on past dates. The factor study runs again by itself
  once such a feed has gained ten or more days since the last report (see above).
- Three inputs have no historical source and can only be tested once enough of them has
  accumulated: the weekly holder distribution (the TDCC file holds the latest week only),
  insider pledges (latest month only) and the ex-dividend schedule (upcoming events only).
  Metrics that need a long lookback (distance from the 52-week high, one-year valuation
  percentiles) start later than the price history itself.
- Every strategy a user tests is tried on the same history; the more are tried, the more likely one
  looks good by chance. Each result states how many different strategies the user had already
  tested.
- Costs are fees and transaction tax only; no slippage, no market impact.
- Signed-in users only; an API key or an anonymous caller is refused. Each user may have 3 runs
  waiting at a time and 60 new runs per Taipei day; a proposal also counts against the daily
  language-model quota.
- The model can only use metrics the screener already has; it cannot define new ones.

Request and response shapes are documented in `docs/API.md` ("Strategy lab").

## All listed stocks, quick view and watchlist

Search (`GET /api/v1/instruments/search?q=`) covers **every** listed stock in the
latest `market_stock_daily` session, by code or name, merged with the instruments
that already have stored history. Each result carries `tracked`: `true` means the
adjusted history is stored (signals, backtests and forecasts answer immediately),
`false` means the stock is only known from the whole-market snapshot.

```bash
# Instant, no exchange calls: ~17 months of quotes, institutional flows and credit
curl "http://127.0.0.1:18100/api/v1/stocks/2330/overview"
```

`/stocks/{symbol}/overview` (a bare code or `2330.TW`) is built purely from the
snapshot table, so any listed stock opens at once. `full_analysis` reports whether
the stored history is enough for the signal engine: `ready`; `preparing` (a
deduplicated background job for the sync worker was just queued, usually minutes);
or `insufficient` (already synced but too few bars, e.g. a new listing). The
five-session flow sums use the newest sessions whose institutional report is out;
`flows_through` says which date that is, since quotes land hours before the report.

Signed-in (Google) users get a personal watchlist, capped by `WATCHLIST_MAX_ITEMS`
(default 25; the add is serialized per user in the database, so concurrent requests
cannot exceed it):

```bash
curl http://127.0.0.1:18100/api/v1/watchlist                 # list + latest quote/flows
curl -X PUT    http://127.0.0.1:18100/api/v1/watchlist/2330   # add; 409 when full, 404 if unlisted
curl -X DELETE http://127.0.0.1:18100/api/v1/watchlist/2330   # remove
```

Adding a stock queues its history sync, so it is usually ready for full analysis by
the time it is opened. A watchlist needs a user session: API keys and the legacy
dashboard password have no user, and get 403. ETFs are not covered yet because
the snapshot only contains common stocks.

## Local development

The project requires Python 3.12 or newer. `uv` can install a managed Python:

```bash
uv sync
uv run --all-groups pytest
uv run --all-groups ruff check .
```

### Integration tests (real PostgreSQL / Redis)

`uv run --all-groups pytest` skips the database tests unless their URLs are set. CI
runs them in the job "Backend integration (Postgres + Redis)". Locally, use a
**dedicated, throwaway** database (the tests clear job queues and write rows, so never
point them at a database a live worker uses):

```bash
docker compose up -d postgres redis   # or any Postgres 17 / Redis 7
docker compose exec postgres psql -U quant -d postgres -c "create database quant_signal_ci"
export DATABASE_URL=postgresql+asyncpg://quant:quant@127.0.0.1:15432/quant_signal_ci
export QUANT_TEST_DATABASE_URL=$DATABASE_URL QUOTES_TEST_DATABASE_URL=$DATABASE_URL
export QUOTES_TEST_REDIS_URL=redis://127.0.0.1:6379/15   # use a spare Redis db number
uv run --all-groups alembic upgrade head
uv run --all-groups pytest tests/test_postgres_integration.py \
  tests/test_quote_storage_integration.py tests/test_schema_drift.py
```

Add `CI_REQUIRE_INTEGRATION=1` to turn skipped integration tests into failures (what
CI does). The tests clean up after themselves and can be run repeatedly. Without
`QUOTES_TEST_REDIS_URL` the Redis tests are skipped.

Start only PostgreSQL:

```bash
docker compose up -d postgres
uv run alembic upgrade head
uv run quant-signal-seed-demo
```

Run each process:

```bash
uv run quant-signal-api
uv run quant-signal-worker
uv run quant-signal-mcp
```

Run the frontend locally:

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

The dashboard combines the deterministic signal, factor evidence, anomaly
alerts, optional LLM guidance, and durable backtest workflow. Set
`NEXT_PUBLIC_QUANT_API_URL` at frontend build time when the REST API is not
available at `http://127.0.0.1:18100`.

## MCP tools

The MCP server exposes:

- `get_data_status`
- `search_symbol`
- `sync_symbol_data`
- `analyze_symbol`
- `get_market_regime`
- `get_market_environment`
- `get_signal_alerts`
- `analyze_chip_flow`
- `analyze_news_sentiment`
- `get_stock_events`
- `get_market_risk_flags`
- `start_backtest`
- `get_backtest_status`
- `get_backtest_report`
- `get_analysis_context`
- `generate_llm_analysis`
- `generate_debate_analysis`

`search_symbol` resolves a company name (e.g. `台積電`) or a partial ticker
(e.g. `2330`) to exact symbols, ranked by match quality. An external agent
should call it first whenever it only has a name or an uncertain ticker, then
pass the resolved symbol to the other tools. Company names are only
populated for symbols synced through `quant-signal-sync-data symbol`
(the official TWSE/TPEx response carries the name); demo-seeded symbols have
no name.

Every tool's `as_of` is optional and defaults to today, matching the REST
API. If a symbol still doesn't have enough point-in-time history (the engine
requires 60+ bars), the error names the earliest synced date for that symbol
so an agent can retry with a valid `as_of`, or call `sync_symbol_data` first.

`get_analysis_context` is intended for an external agent. It returns one
validated evidence bundle without invoking the built-in LLM.

`generate_llm_analysis` invokes the optional configured model.

`generate_debate_analysis` runs a bull/bear debate over the same evidence
bundle before returning a synthesized verdict — see
[Bull/bear debate analysis](#bullbear-debate-analysis).

`get_market_regime` remains as a compact compatibility tool. `^TWII` is
translated to the `TW` market. New integrations should use
`get_market_environment` to receive all six factors, source observations, and
market alerts.

## Market environment model

The market environment is not inferred from one index ticker. Each daily
`MarketObservation` contains breadth and capital evidence with its own
`available_at`, source, and revision:

- advancing, declining, and unchanged issues
- issues above MA20 and MA60
- 52-week highs and lows
- up-volume and down-volume
- total turnover
- foreign, investment-trust, and dealer net flow
- futures net open interest
- margin and short balance

The six normalized factors are combined as follows:

```text
participation       25%
advance / decline   20%
breadth momentum    15%
volume breadth      15%
institutional flow  15%
leverage quality    10%
```

The combined regime is `risk_on` at 65 or above, `neutral` from 45 to 64.99,
and `risk_off` below 45. Backtests that specify `"market": "TW"` block new
entries and move to cash during a point-in-time `risk_off` environment.

The demo seed creates synthetic observations only to prove the data path. The
TWSE and TPEx providers supply official listed/OTC breadth, cash institutional
flow, margin, and short-balance data. TAIFEX futures positioning remains to be
connected.

## Research workflow direction

The next research layer should keep natural-language strategy design separate
from execution:

```text
Natural-language idea -> validated StrategySpec -> deterministic backtest
                      -> risk and robustness report -> versioned iteration
```

`StrategySpec` should explicitly record the universe, factor definitions,
rebalance schedule, weighting, benchmark, cost assumptions, and market-regime
gate. Generated code must not be executed directly without validation.

It also exposes the read-only resource:

```text
quant://server/info
```

### Remote MCP

Connect an MCP client to:

```text
http://127.0.0.1:18101/mcp
```

Use MCP Inspector during development:

```bash
npx -y @modelcontextprotocol/inspector
```

### Local stdio MCP

For an agent that launches the server as a subprocess:

```json
{
  "mcpServers": {
    "quant-signal": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/quant-signal-server",
        "run",
        "quant-signal-mcp"
      ],
      "env": {
        "MCP_TRANSPORT": "stdio",
        "DATABASE_URL": "postgresql+asyncpg://quant:quant@127.0.0.1:15432/quant_signal"
      }
    }
  }
}
```

## Point-in-time rules

Every market observation has:

- `trading_date`
- `available_at`
- `ingested_at`
- `source`
- `revision`
- `payload_hash`

The signal engine excludes:

- observations after `as_of`
- revisions whose `available_at` is after `as_of`

The MVP uses daily decision dates. A production intraday version should replace
the date cutoff with an exact timezone-aware `decision_at`.

## Backtest semantics

The backtester uses this timeline:

```text
T-1 close: calculate signal using information available through T-1
T open:    apply the new target position and transaction costs
T -> T+1:  earn the open-to-open return
```

This prevents a same-bar close-to-open look-ahead.

Current strategy mechanics:

- long or cash
- enter when score is at least `entry_score`
- exit when score is below `exit_score`
- fees and slippage charged on position turnover

## Database tables

- `instruments`
- `bars_daily`
- `signal_snapshots`
- `backtest_jobs`
- `fetch_coverage`
- `sync_jobs`
- `market_stock_daily`
- `market_events`, `market_risk_flags`, `monthly_revenue`
- `users`, `user_sessions`, `usage_counters`
- `watchlist_items`
- `ai_advice`, `ai_advice_outcomes`
- `regulator_notices` (the FSC's official RSS items; the poll state of its feeds is in `news_feed_state`)

(The data-health page reads these tables and adds none.)

The first migration is under `migrations/versions/0001_initial.py`.

## Deliberate MVP limitations

- Daily bars only.
- No authentication on REST or MCP; bind to localhost only.
- Built-in LLM support currently targets OpenAI-compatible chat-completion APIs.
- The backtest is long/cash and single-asset.
- No benchmark performance report yet; benchmark bars currently affect relative strength.
- No portfolio optimizer.
- The MCP SDK is pinned to stable v1 (`<2`) to avoid an unreviewed major migration.

Do not expose the current MCP HTTP endpoint publicly until authentication,
authorization scopes, rate limits, and audit logging are added.

## Next implementation slices

1. TAIFEX futures point-in-time ingestion
2. Historical benchmark and event-study reports
3. Strategy definitions and immutable version hashes
4. Authentication and tool scopes
5. Notification adapters (the daily sync scheduler is done)
6. News evidence and multi-step agent policies

This software is a research scaffold, not investment advice or an automated
execution system.

## Forecast lab and backtest comparison

The dashboard's stock page (`/stock/<symbol>`) shows the signal; strategy backtests and forecasts have their own views.
Backtests accept initial capital, per-side fees/slippage, and an additional
sell-side tax in basis points. New reports include transaction costs, a
same-instrument buy-and-hold curve, and excess return. Both portfolios remain
marked to market at the end; neither assumes a forced closing sale. The selected
benchmark symbol still feeds the relative-strength signal, rather than the
buy-and-hold comparison.

`POST /api/v1/forecasts` accepts `symbol`, `as_of`, `horizon` (1, 5, or 20),
`lookback` (60–512), and `model` (`bootstrap` or `kronos`). Taiwan trading dates
come from the XTAI calendar; unforeseen closures are not guaranteed. All price
history is adjusted onto the latest raw-price scale. Baseline scenarios resample
historical daily log returns with a fixed seed. Their 10–90 percentile range is
an uncalibrated scenario interval, not a guaranteed confidence interval.

Baseline evaluation uses up to 24 non-overlapping chronological windows, filters
records by their availability at each origin, and reports normalized absolute
error, no-change baseline error, direction accuracy, and interval coverage.
**This evaluation describes the bootstrap model only, including when the displayed
forecast comes from Kronos.** Kronos forecasts do not drive strategy executions.

The optional Kronos-small sidecar is separate from the language-model analyst:

```sh
docker compose -f docker-compose.yml -f docker-compose.kronos.yml up -d --build
```

It uses a pinned upstream source commit, loads model weights into a persistent
cache, and returns 16 individual sampled paths instead of averaging samples
before calculating their range. Startup downloads weights from Hugging Face.
`GET /api/v1/forecasts/status` reports availability; failures never silently
substitute another model. On macOS the same server can run directly with PyTorch
MPS, `PYTHONPATH` pointing to the pinned Kronos checkout, and the API's
`KRONOS_URL=http://127.0.0.1:18102`. `KRONOS_DEVICE=cpu` forces CPU inference.

### Running Kronos on another machine

The inference service in `kronos-service/` is a standalone image, so it does not
have to share a host with the API. CI (`.github/workflows/kronos-image.yml`)
publishes CPU images with the weights baked in, for `linux/amd64` and
`linux/arm64`, to GitHub Container Registry:

```text
ghcr.io/<owner>/kronos-service:small   # NeoQuasar/Kronos-small (also :latest)
ghcr.io/<owner>/kronos-service:base    # NeoQuasar/Kronos-base, the largest open model
```

```bash
docker run -d --name kronos -p 8002:8002 \
  -e KRONOS_API_KEY="$(openssl rand -hex 24)" \
  ghcr.io/<owner>/kronos-service:small
```

Then point the API at it with `KRONOS_URL=https://your-host:8002` and the same
`KRONOS_API_KEY`; the API sends it as `Authorization: Bearer`, and the service
rejects `/predict` without it (`/health` stays open for probes). With no key set
the service is open, which is only appropriate on a private network. Put TLS in
front of it (a reverse proxy or tunnel) before exposing it publicly.

Optional service settings: `KRONOS_MODEL`, `KRONOS_TOKENIZER`, `KRONOS_DEVICE`
(`cpu`, `cuda:0`, `mps`), `KRONOS_THREADS`, `KRONOS_LOAD_MODEL=0` (start without
weights for smoke tests). The published images are CPU-only; a GPU needs a CUDA
build of PyTorch. Kronos-base is about 4x the size of small, so expect it to be
several times slower on CPU. `/predict` returns `{"paths", "model"}` so every
forecast records which model produced it.

## Coolify migration

Use the GitHub App with branch `main`, Docker Compose build pack, and
`/docker-compose.coolify.yml`. Only the `gateway` service needs a public HTTPS
domain, targeting port 8080. The frontend uses same-origin API URLs. PostgreSQL,
API, worker, MCP, and Kronos stay on the application network; `/mcp` is forwarded
through the gateway with existing API-key authentication.

Transfer existing `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, dashboard
credentials, API-auth settings, and LLM settings as private Coolify environment
variables. Rewrite only the database host in `DATABASE_URL` to `postgres:5432`.
Do not commit secrets. Restore a consistent PostgreSQL custom-format dump into
the new database, compare table counts, and verify authenticated requests,
backtest execution, and prediction before switching clients. Coolify is the only
production environment; the earlier Zeabur deployment is retired. The separate deployment
file does not publish database or inference ports and does not run demo seeding.
After preloading a complete verified model cache, `KRONOS_OFFLINE=1` skips Hub
network lookups on startup; leave it unset for first-time weight downloads.

### Independently managed Coolify services

The `deploy/coolify/split/` files each define one application: API, worker, MCP,
frontend, Kronos, and gateway. Configure each as its own GitHub-backed Coolify
application with the corresponding Compose path and repository root as the base
directory. The private `stock-private` network connects their unique `stock-*`
aliases. PostgreSQL is a native Coolify PostgreSQL resource on that destination;
its UUID is the database hostname. Only the gateway has a public domain.

Use watch paths so frontend changes deploy the frontend, model-service changes
deploy Kronos, and backend changes deploy API/worker/MCP. PostgreSQL never follows
Git pushes. The gateway uses runtime Docker DNS and retains the existing website
and MCP URLs. Kronos keeps the existing external model-cache volume. Database
migration uses a fresh native database volume and a verified dump; the former
stack's PostgreSQL volume is retained for recovery.
