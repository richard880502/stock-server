from datetime import date
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LLMProvider = Literal["openai_compatible", "anthropic"]
AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # A blank variable means "not set" (same as ${VAR:-default} in the compose
        # files). Coolify keeps passing variables a compose file stopped referencing,
        # with an empty value; without this a blank SYNC_ENABLED crashes the worker.
        env_ignore_empty=True,
    )

    database_url: str = "postgresql+asyncpg://quant:quant@127.0.0.1:15432/quant_signal"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=18100, ge=1, le=65535)
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=18101, ge=1, le=65535)
    mcp_transport: str = "streamable-http"
    mcp_stateless_http: bool = True
    backtest_poll_seconds: float = Field(default=2.0, gt=0)
    sync_enabled: bool = True
    sync_poll_seconds: float = Field(default=5.0, gt=0)
    sync_lookback_days: int = Field(default=500, ge=60)
    sync_max_attempts: int = Field(default=3, ge=1)
    sync_stale_after_seconds: float = Field(default=1800, gt=0)
    # Taipei local times (24h, comma separated) after which the daily refresh is
    # queued. The second run picks up reports the exchanges publish late in the
    # evening (credit balances).
    sync_daily_time: str = Field(default="15:30,21:45", pattern=r"^\d{2}:\d{2}(,\d{2}:\d{2})*$")
    # Per-company Google News search (secondary source, watchlist/tracked symbols only): Taipei
    # times like sync_daily_time. Moved off 08:30, the slot Google answered with HTTP 429.
    news_sync_enabled: bool = True
    news_sync_time: str = Field(default="10:20,15:40", pattern=r"^\d{2}:\d{2}(,\d{2}:\d{2})*$")
    news_sync_max_symbols: int = Field(default=20, ge=0)
    # Seconds between per-company queries to Google News (be polite).
    news_sync_delay_seconds: float = Field(default=1.5, ge=1.0)
    # Comma-separated RSS/Atom feed URLs read whole and matched to symbols by code/name.
    news_feed_urls: str = ""
    # Claude model used only to classify headlines (cheap on purpose; the analyst and
    # debate models are unchanged). Empty falls back to ANTHROPIC_MODEL.
    news_anthropic_model: str | None = "claude-haiku-5-5"
    # How far back the whole-market snapshot is filled on first run.
    sync_market_lookback_days: int = Field(default=520, ge=30)
    # Oldest day the whole-market history is filled back to, gradually and off-session
    # (MARKET_HISTORY_START=off disables; a blank variable means the default).
    market_history_start: date | None = date(2019, 1, 1)
    market_history_days_per_tick: int = Field(default=1, ge=1, le=10)
    market_history_retry_minutes: float = Field(default=10.0, gt=0)

    # Daily index closes (大盤位置), filled the same way (INDEX_HISTORY_START=off disables).
    index_history_start: date | None = date(2019, 1, 1)
    # Months of one exchange per tick (one request each).
    index_history_months_per_tick: int = Field(default=4, ge=1, le=12)
    index_history_retry_minutes: float = Field(default=10.0, gt=0)

    @field_validator("market_history_start", "index_history_start", mode="before")
    @classmethod
    def _history_off(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().lower() in {"", "off", "none"}:
            return None
        return value

    # Official TWSE/TPEx events, risk flags and monthly revenue (run by the sync worker).
    official_events_enabled: bool = True
    official_events_material_minutes: int = Field(default=30, ge=5, le=240)
    official_events_retry_minutes: float = Field(default=10.0, gt=0)
    # Whole-market multi-factor screener snapshot (computed by the sync worker, never per request).
    screener_enabled: bool = True
    screener_retention_sessions: int = Field(default=60, ge=1)
    screener_backfill_sessions: int = Field(default=5, ge=1)
    # Factor study (因子成效): the sync worker's slow batch that measures every screener metric
    # and preset against later returns. Runs outside the trading session, a few times a week.
    factor_study_enabled: bool = True
    # Limits the study to this many of the newest sessions; unset (or blank) means all the
    # stored history. An interrupted run continues where it stopped.
    factor_study_max_sessions: int | None = Field(default=None, ge=60)

    @field_validator("factor_study_max_sessions", mode="before")
    @classmethod
    def _all_sessions(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().lower() in {"", "all", "none"}:
            return None
        return value
    # Whole-market holder data: TDCC weekly shareholding distribution (大戶/散戶持股) and
    # TWSE/TPEx shares outstanding + foreign holding (also run by the sync worker).
    holders_tdcc_enabled: bool = True
    holders_foreign_enabled: bool = True
    # Weekdays re-checked for foreign holding on each run (only missing ones are fetched).
    holders_foreign_days: int = Field(default=5, ge=1, le=30)
    # Trading days of shares-outstanding / foreign-holding history to fill (0 = only the live
    # window); market cap, turnover rate and "% of shares" metrics need it for past dates.
    holders_foreign_backfill_sessions: int = Field(default=2000, ge=0, le=3000)
    holders_foreign_backfill_per_tick: int = Field(default=1, ge=1, le=10)
    holders_retry_minutes: float = Field(default=10.0, gt=0)
    kronos_url: str | None = None
    kronos_api_key: SecretStr = SecretStr("")
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:13000,http://127.0.0.1:13000"
    api_auth_enabled: bool = False
    llm_enabled: bool = False
    # "openai_compatible": any chat-completions server (local vLLM / Ollama / hosted).
    # "anthropic": Claude through the official Anthropic SDK (ANTHROPIC_* settings below).
    llm_provider: LLMProvider = "openai_compatible"
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str | None = None
    llm_api_key: SecretStr = SecretStr("local")
    llm_temperature: float = Field(default=0.2, ge=0, le=2)
    llm_max_tokens: int = Field(default=1800, gt=0)
    llm_timeout_seconds: float = Field(default=120, gt=0)
    judge_llm_enabled: bool = False
    judge_llm_provider: LLMProvider = "openai_compatible"
    judge_llm_base_url: str = "http://127.0.0.1:11434/v1"
    judge_llm_model: str | None = None
    judge_llm_api_key: SecretStr = SecretStr("local")
    judge_llm_temperature: float = Field(default=0.2, ge=0, le=2)
    judge_llm_max_tokens: int = Field(default=1800, gt=0)
    judge_llm_timeout_seconds: float = Field(default=120, gt=0)
    # Claude (LLM_PROVIDER / JUDGE_LLM_PROVIDER = "anthropic"). The OpenAI-style
    # LLM_MODEL / LLM_TEMPERATURE / LLM_MAX_TOKENS settings do not apply to Claude:
    # current Claude models take no temperature, and max_tokens also covers thinking.
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model: str = "claude-opus-5-6"
    judge_anthropic_model: str | None = None  # defaults to anthropic_model
    anthropic_effort: AnthropicEffort = "medium"
    anthropic_max_tokens: int = Field(default=16000, gt=0)
    anthropic_timeout_seconds: float = Field(default=600, gt=0)
    searxng_proxy_url: str | None = None
    searxng_proxy_key: SecretStr = SecretStr("")
    dashboard_password: SecretStr = SecretStr("")
    # Google sign-in (OAuth authorization-code flow with PKCE, handled by the API).
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    # Where Google sends the browser back; must match the console exactly, e.g.
    # https://example.com/api/v1/auth/google/callback
    google_redirect_uri: str = ""
    # Where to send the browser after login (the dashboard origin); "" = same origin.
    frontend_url: str = ""
    # Signs the short-lived OAuth state cookie. Set a long random value in production.
    session_secret: SecretStr = SecretStr("")
    session_ttl_days: int = Field(default=30, ge=1, le=365)
    # Comma-separated allow-lists, applied after Google confirms the email. Both empty
    # means any verified Google account may sign in.
    auth_allowed_emails: str = ""
    auth_allowed_email_domains: str = ""
    # Daily per-user limits on the expensive endpoints (API keys are exempt).
    quota_llm_per_day: int = Field(default=20, ge=0)
    quota_forecast_per_day: int = Field(default=100, ge=0)
    quota_sync_per_day: int = Field(default=50, ge=0)
    quota_backtest_per_day: int = Field(default=50, ge=0)
    watchlist_max_items: int = Field(default=25, ge=1, le=500)
    playbook_max_holdings: int = Field(default=50, ge=1, le=500)
    dashboard_api_key: SecretStr = SecretStr("")
    quotes_enabled: bool = False
    quotes_redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    quotes_max_symbols: int = Field(default=200, ge=1, le=200)
    quotes_max_connections_per_user: int = Field(default=5, ge=1, le=50)
    shioaji_api_key: SecretStr = SecretStr("")
    shioaji_secret_key: SecretStr = SecretStr("")
    shioaji_simulation: bool = False
    # Official 1-minute bars (Shioaji kbars) fill the minutes the live feed missed.
    quotes_backfill_enabled: bool = True
    # Taipei time after which the day's minutes are replaced with official kbars.
    quotes_backfill_after_close: str = Field(default="14:35", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # Shioaji allows 270 kbars queries during the session; keep the rest for manual use.
    quotes_backfill_intraday_max: int = Field(default=150, ge=0, le=250)
    # After the close, collect the whole listed + OTC market (~2,000 symbols, watched
    # ones first). At 40 queries / 10 s that takes ~9 minutes and ~30 MB of traffic.
    quotes_backfill_whole_market: bool = True
    quotes_backfill_max_symbols: int = Field(default=2500, ge=1, le=4000)
    # Stop history queries and snapshots when today's remaining Shioaji traffic
    # (api.usage().remaining_bytes) drops below this reserve, so live quotes keep flowing.
    quotes_usage_reserve_mb: int = Field(default=100, ge=0, le=10000)
    # Whole-market snapshots (latest price for every stock) every N minutes in the session.
    quotes_snapshot_minutes: int = Field(default=10, ge=0, le=60)
    # Keep this many months of 1-minute bars (0 keeps everything).
    minute_bars_retention_months: int = Field(default=0, ge=0, le=240)
    # Securities-lending short selling, day trading, insider pledges and dividend forecasts
    # (official TWSE/TPEx data, run by the sync worker).
    short_data_sbl_enabled: bool = True
    short_data_daytrade_enabled: bool = True
    short_data_insider_enabled: bool = True
    short_data_dividend_enabled: bool = True
    # Past sessions filled gradually (off-session) before the recent window.
    short_data_backfill_sessions: int = Field(default=2100, ge=0, le=3000)
    short_data_backfill_per_tick: int = Field(default=2, ge=1, le=10)
    short_data_retry_minutes: float = Field(default=10.0, gt=0)
    # Official valuation (P/E, P/B, dividend yield), monthly-revenue history and quarterly
    # financial statements (sync worker). The backfills are bounded, gradual and off-session.
    fundamentals_valuation_enabled: bool = True
    fundamentals_revenue_history_enabled: bool = True
    fundamentals_financials_enabled: bool = True
    # The month still open for filing (days 1-10): polled so a company's revenue shows up
    # soon after it files, stamped with the time first seen.
    fundamentals_revenue_early_enabled: bool = True
    fundamentals_revenue_early_interval_minutes: int = Field(default=120, ge=10, le=1440)
    # Trading days of valuation history to fill (0 = only the live window).
    valuation_backfill_sessions: int = Field(default=2000, ge=0, le=3000)
    # Back to 2018, so a year-over-year figure exists for every month the daily history
    # (from 2019) covers; each month is two MOPS pages, stamped with its filing deadline.
    revenue_backfill_months: int = Field(default=108, ge=0, le=120)
    financials_backfill_quarters: int = Field(default=12, ge=0, le=40)
    # Valuation days / revenue months fetched per worker tick during a backfill.
    fundamentals_backfill_per_tick: int = Field(default=3, ge=1, le=20)
    fundamentals_retry_minutes: float = Field(default=10.0, gt=0)
    # Pause between MOPS requests (the site throttles bursts).
    fundamentals_mops_interval_seconds: float = Field(default=3.0, ge=0.5, le=60)
    # TAIFEX derivatives (futures/options positioning, P/C ratio, large traders, single-stock
    # futures, VIX), fetched by the sync worker once the day's reports are published.
    derivatives_enabled: bool = True
    # Sessions back-filled gradually and off-session; 0 disables the back-fill.
    derivatives_backfill_sessions: int = Field(default=120, ge=0, le=500)
    # Taipei time from which the day's reports are polled (day session closes 13:45).
    derivatives_after_close: str = Field(default="15:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # TAIFEX redirects clients that burst, so keep the spacing generous.
    derivatives_request_interval_seconds: float = Field(default=6.0, ge=1.0)
    derivatives_requests_per_tick: int = Field(default=4, ge=1, le=50)
    derivatives_retry_minutes: float = Field(default=15.0, gt=0)
    # Older TXO institutional options history (and recent days the official feed missed),
    # from FinMind's keyless republication of the TAIFEX figures; behind the market-page
    # 外資選擇權傾向 indicator.
    options_history_enabled: bool = True
    options_history_start: date = date(2019, 1, 2)
    options_history_requests_per_tick: int = Field(default=1, ge=1, le=10)
    # Total wall-clock budget of each official-data side feed inside one worker tick; a feed
    # that is still running is cancelled (it commits what it finished and resumes from
    # fetch_coverage next tick) so a hanging exchange cannot delay the price sync.
    side_feed_budget_seconds: float = Field(default=90.0, gt=0, le=3600)

    # Paper trading (模擬交易): simulation only, never places a real order.
    paper_trading_enabled: bool = True
    # Seconds between matcher passes over working orders during the session.
    paper_match_seconds: float = Field(default=3.0, gt=0)
    # Ticks of slippage on every simulated fill (no order book to walk).
    paper_slippage_ticks: int = Field(default=1, ge=0, le=5)
    paper_max_accounts: int = Field(default=3, ge=1, le=20)
    # AI trade proposals (AI 提案): the model suggests, a deterministic layer sizes and caps.
    paper_proposals_enabled: bool = True
    # Largest share of equity one symbol may reach after a proposed buy.
    paper_proposal_max_position_pct: float = Field(default=0.20, gt=0, le=1)
    # Largest loss, as a share of equity, if the proposed stop is hit (costs included).
    paper_proposal_max_risk_pct: float = Field(default=0.02, gt=0, le=1)
    # Per-fill commission minimum of odd-lot (盤中零股) orders, NT$; board lots keep NT$20.
    paper_odd_lot_min_commission: int = Field(default=1, ge=0, le=20)

    # International linkage data (國際連動資料): TAIFEX night session, US closes, USD/TWD. The
    # master flag and one flag per source, so one broken source can be switched off alone.
    international_enabled: bool = True
    international_night_enabled: bool = True  # TAIFEX after-hours TX session
    international_fx_enabled: bool = True  # TAIFEX daily USD/TWD reference rate
    international_vix_enabled: bool = True  # Cboe VIX history file
    international_fred_enabled: bool = True  # FRED Nasdaq-100 and S&P 500
    # Expected dates back-filled (newest first, never during the Taiwan session); max 60.
    international_backfill_sessions: int = Field(default=60, ge=0, le=60)
    # Night-session volume (contracts) below which a night series is marked thin (成交稀少).
    international_thin_volume: int = Field(default=30, ge=0)
    international_requests_per_tick: int = Field(default=5, ge=1, le=20)
    international_retry_minutes: float = Field(default=30.0, gt=0)
    # Pause between requests to FRED / Cboe (TAIFEX keeps its own, larger spacing).
    international_request_interval_seconds: float = Field(default=3.0, ge=1.0)

    # --- News media layer (媒體面): whole-feed ingestion, classification catch-up, retention ---
    # Public Taiwan finance RSS feeds read by default, merged with ``news_feed_urls``. 中央社 and
    # 自由時報 allow RSS headlines for non-commercial use with attribution, Yahoo allows display
    # with source and link (see ``application/news_feeds.py``); a feed that turns hostile, or a
    # publisher that has not agreed to a commercial site, is switched off by host in
    # ``news_feed_disabled_hosts`` without a code change.
    news_default_feeds: str = (
        "https://feeds.feedburner.com/rsscna/finance,"
        "https://feeds.feedburner.com/rsscna/technology,"
        "https://news.ltn.com.tw/rss/business.xml,"
        "https://tw.stock.yahoo.com/rss?category=tw-market,"
        "https://tw.news.yahoo.com/rss/finance"
    )
    # Comma-separated hosts (a feed's own host or its publisher host, e.g. cna.com.tw) to skip.
    news_feed_disabled_hosts: str = ""
    news_feed_enabled: bool = True
    # Minutes between feed polls inside the Taipei window below (never at the open/close).
    news_feed_poll_minutes: int = Field(default=30, ge=10)
    news_feed_window: str = Field(default="07:00-22:00", pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    # Hard cap on HTTP requests to feeds per Taipei day, across every feed.
    news_feed_requests_per_day: int = Field(default=240, ge=1)
    # How long a feed that answered 403/429/a challenge is left alone.
    news_feed_backoff_hours: float = Field(default=6.0, gt=0)
    # Classification catch-up: rows labelled per Taipei day (fresh + backlog) and per run.
    news_classify_daily_rows: int = Field(default=800, ge=0)
    news_classify_run_rows: int = Field(default=60, ge=1)
    # Raw headline retention in days (daily aggregates are kept).
    news_retention_days: int = Field(default=180, ge=30)
    # Publisher hosts whose feed headlines may be placed in an AI prompt. Only 中央社: its
    # robots.txt (2026-11-29) declares `Content-signal: search=yes, ai-input=yes, ai-train=no`.
    # 自由時報 and Yahoo state no AI-input permission, so their headlines are shown to users and
    # counted in the aggregates but never sent to a model. Empty = no feed headline reaches a
    # prompt (the behaviour before the media layer).
    news_feed_ai_input_hosts: str = "cna.com.tw"
    # Regulator notices (主管機關公告): the Financial Supervisory Commission's own RSS feeds
    # (新聞稿, 重要公告, 裁罰案件, 法令函釋), read through the same guard as the media feeds but
    # with a budget of their own. Display and counting only: never an AI prompt, a sentiment
    # score or a media-attention count. A regulator publishes in office hours, a few items a
    # day, so the default is one poll per feed every 4 hours inside the window below (three
    # polls a day, 12 requests across the four feeds); the daily cap is twice that.
    regulator_feed_enabled: bool = True
    regulator_feed_poll_minutes: int = Field(default=240, ge=60)
    regulator_feed_window: str = Field(default="08:30-19:00", pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    regulator_feed_requests_per_day: int = Field(default=24, ge=1)
    # Crowd layer (群眾面): the PTT Stock board, aggregates only (robots/terms findings:
    # infrastructure/providers/ptt.py). Anonymous GETs, one at a time, never closer than the
    # interval (floor 3 s, enforced in code), a hard daily request budget, run times outside the
    # 08:55-09:10 / 13:20-13:40 Taipei open/close windows (enforced in code too).
    social_ptt_enabled: bool = True
    social_ptt_daily_budget: int = Field(default=120, ge=0, le=500)
    social_ptt_times: str = Field(
        default="09:40,13:50,18:10,22:30", pattern=r"^\d{2}:\d{2}(,\d{2}:\d{2})*$"
    )
    social_ptt_request_interval_seconds: float = Field(default=3.0, ge=3.0)
    social_ptt_max_index_pages: int = Field(default=3, ge=1, le=10)
    social_ptt_title_retention_days: int = Field(default=30, ge=1, le=365)
    social_ptt_block_hours: float = Field(default=12.0, ge=1.0, le=72.0)
    # AI advice review (AI 成績單): the daily DB-only job that measures stored advice against
    # what the stock did afterwards. No network, no model calls.
    advice_review_enabled: bool = True
    # 進出場建議 (playbook): the rule verdicts and their record (no model involved), and the
    # optional bull/bear debate on top of them, off until it has been tried on real stocks.
    playbook_enabled: bool = True
    playbook_debate_enabled: bool = False
    # Debates started per Taipei day by everyone together: a failed one gives its user the use
    # back but may still have cost money, so the per-user quota alone does not limit the bill.
    playbook_debate_daily_cap: int = Field(default=150, ge=0)
    # 規則追蹤帳戶: the playbook's live signals mirrored into two site-owned paper accounts.
    # Read by the ingest service (the mirror job) and by the api (listing and read access).
    playbook_paper_enabled: bool = True
    playbook_paper_initial_cash: int = Field(default=1_000_000, ge=100_000)
    # Each trade gets this share of the account's equity.
    # 40 names (two lists of 20) at 2.25% leave room for the 10% every buy reserves above the
    # last close, so a whole new list fits on its first day.
    playbook_paper_slot_pct: float = Field(default=2.25, gt=0, le=20)

    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def llm_errors(self) -> list[str]:
        if not self.llm_enabled:
            return ["LLM_ENABLED"]
        missing: list[str] = []
        if self.llm_provider == "anthropic":
            if not self.anthropic_api_key.get_secret_value():
                missing.append("ANTHROPIC_API_KEY")
            if not self.anthropic_model:
                missing.append("ANTHROPIC_MODEL")
            return missing
        if not self.llm_base_url:
            missing.append("LLM_BASE_URL")
        if not self.llm_model:
            missing.append("LLM_MODEL")
        return missing


@lru_cache
def get_settings() -> Settings:
    return Settings()
