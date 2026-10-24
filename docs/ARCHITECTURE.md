# ZenithGrid Architecture

> Machine-readable catalogs: [`index.json`](architecture/index.json) (version, stack, data flow) · [`backend.json`](architecture/backend.json) (routers, models, services) · [`frontend.json`](architecture/frontend.json) (pages, components, contexts)

## Stack & Deployment

| Layer | Technology |
|-------|-----------|
| Backend | FastAPI + SQLAlchemy (async) + PostgreSQL |
| Frontend | React 18 + TypeScript + Vite + TailwindCSS |
| State | React Context (app) + React Query (server) |
| Charts | TradingView Lightweight Charts |
| Auth | JWT (python-jose) + bcrypt + TOTP MFA (pyotp) + Email MFA (AWS SES) |
| Encryption | MultiFernet (AES-128-CBC + HMAC-SHA256) with key rotation |
| Email | AWS SES (IAM role auth, us-east-1) |
| Deployment | AWS Lightsail `zenithgrid-large` (Ubuntu 24.04) + nginx + native systemd units; Cloudflare-proxied A records. |
| Exchange | Coinbase (HMAC/CDP), ByBit V5, MT5 Bridge |
| AI | Anthropic Claude, OpenAI GPT, Google Gemini |

The backend runs natively on Lightsail. Python web and trader use `zenithgrid-web.service` and `zenithgrid-trader.service` on `127.0.0.1:8100` and `:8101`; Rust web runs on `:8200` and receives the API routes in its verified nginx route map, with Python as fallback. The Lightsail Rust shipper generates the map from the exact release's `parity/route_ledger.json`; activation installs the map, runs `nginx -t`, reloads nginx, and restores the previous map if validation or reload fails. Rust shadow-stream is separate from the Python trading role and stays paused when its process-local REST use would interfere with Python warmup.

**Production status (2026-10-24 20:25 UTC):** Lightsail runs Python
`v3.63.36` and Rust web `rust-0.9.45`. Python web, Python trader, and Rust web
are active; Python remains the sole trading executor and the Rust stream is
paused. Fedora remains stopped. No database migration ran for v3.63.36.

At 20:25 UTC warmup reported 12.9% candle coverage (670/3,095 series ready),
39 gaps, 21 parked-exempt series, 11 active live gaps, 335 evaluations
complete, 144 stale observations, one blocked evaluation/minute, and no REST
429s. Live gaps had briefly reached zero at 20:24 and then returned. A scoped
query at 20:14 found zero trades across paper accounts in the prior 30
minutes; no later fresh-trade check is recorded. At 20:19, the trader used
86.1% CPU and about 1.15 GiB RSS; host samples showed 38–44% CPU steal and
event-loop lag peaked at 16.8 seconds. Health endpoints are up, but warmup,
trading recovery, and performance are not accepted yet.

Redis checkpoint telemetry queried around 20:22 reported 12,553 `prior_none`
fallbacks since restart: 6,623 shape 3, 4,644 shape 5, 1,284 shape 4, and 2
shape 1. Checkpoint EVAL arguments totaled about 582.6 MB across 3,018
batches, with 568.3 seconds of cumulative client-side EVAL time. A recent
slowlog sample contained 95 full-history EVALs among 100 slow commands (47.4
ms mean, 87.6 ms max). The v3.63.36 Shape-4 sparse-amendment fix is deployed.
The Python Shape-5 candidate anchors on the descriptor tail and counts actual
retained closes after it. Its `capacity - K` append bound applies to those
retained rows plus the incoming close; elapsed interval gaps establish the
timeline only and do not consume capacity. The updated selected critical path
passed 1,809 tests with 9 skipped, including a Redis regression for a
nine-interval gap with one retained missed candle. This Python candidate
remains local and unreleased. A separate Rust parity worktree has its own
ordering guard and Redis regressions; those Rust changes are not included in
this Python candidate. The durable
history buffer was at its 20,000-row ceiling in the 20:14 snapshot, with 29
flush-deadline hits, a 15.92-second latest flush call, and 188 seconds since a
fully drained cycle, with no reported dropped rows or write failures. Logs at
20:19 showed repeated checkpoint delivery delays retaining about 700–900
candles for retry. These metrics identify multiple workload candidates; they
do not prove one root cause for trader CPU.

The route ledger currently reports 306 of 400 API routes Rust-served and
parity-covered (76.5%); 94 API routes remain Python-only. There is no Rust
trader binary, and Python still owns scheduled jobs and all live trading.
Shared REST ownership, 24-hour OHLCV agreement, a 48-hour paper canary, and a
rollback drill remain prerequisites for Rust stream cutover. See
[`STREAM_CUTOVER_PLAN.md`](STREAM_CUTOVER_PLAN.md) and [`HANDOFF.md`](HANDOFF.md)
for the current gates and incident history.
Host nginx serves frontend releases from `/var/www/zenithgrid/current`; releases are built into `frontend/releases` and atomically activated.
Public URL: `https://tradebot.romerotechsolutions.com`
In **PROD mode**, nginx serves the atomically activated frontend release and proxies API traffic to the web process.
In **DEV mode**, a separate Vite dev server provides HMR for frontend development.
Services auto-start on boot.

Brand settings and login images are stored in the private S3 bucket
`zenithgrid-branding-337185442097` in `us-east-1`. Python and Rust read the
same objects using the configured `ZENITH_BRANDING_S3_*` settings. S3 Block
Public Access is enabled; the app proxies image bytes through `/api/brand`
and `/api/brand/images/{filename}`, so browsers never access S3 directly.

---

## 1. System Overview

```mermaid
graph TB
    subgraph Browser
        FE[React Frontend<br/>production build]
    end

    subgraph "Lightsail zenithgrid (Ubuntu 24.04)"
        CF[Cloudflare edge<br/>proxied A records]
        NGX[Nginx<br/>TLS :443 reverse proxy<br/>serves frontend release]
        MGR[systemd system units<br/>zenithgrid-web + zenithgrid-trader]
        WEB[Web process<br/>FastAPI :8100]
        TRADER[Trader process<br/>FastAPI :8101]
        DB[(PostgreSQL 16<br/>local<br/>zenithgrid)]
        BG[Background Tasks<br/>23 scheduled jobs]
        SES[AWS SES<br/>Email Service]
    end

    subgraph "External Services"
        CB[Coinbase API<br/>REST + WebSocket]
        BB[ByBit V5 API<br/>REST + WebSocket]
        MT5[MT5 Bridge<br/>HTTP JSON]
        AI[AI Providers<br/>Claude / GPT / Gemini]
        DEX[DEX Networks<br/>Ethereum / L2s]
        NEWS[News Feeds<br/>RSS / Reddit / YouTube]
        MKT[Market Data<br/>Fear&Greed / Dominance]
    end

    FE <-->|HTTPS| CF
    CF --> NGX
    NGX <-->|API reverse proxy| WEB
    MGR --> WEB
    MGR --> TRADER
    WEB <--> DB
    TRADER <--> DB
    BG --> DB
    WEB <--> CB
    TRADER <--> CB
    TRADER <--> BB
    TRADER <--> MT5
    WEB <--> AI
    TRADER <--> DEX
    BG --> NEWS
    BG --> MKT
    BG --> CB
    BG --> BB
    WEB --> SES
```

---

## 2. Backend Layers

```mermaid
graph TB
    subgraph "API Layer (33 routers)"
        R_AUTH[auth]
        R_BOTS[bots<br/><small>crud / control / ai_logs<br/>indicator_logs / scanner_logs / validation</small>]
        R_POS[positions<br/><small>queries / actions / limit_orders<br/>manual_ops / perps</small>]
        R_ACCT[accounts]
        R_MKT[market_data]
        R_NEWS[news<br/><small>metrics / tts<br/>sources / articles</small>]
        R_TRADE[trading]
        R_OTHER[settings / templates<br/>order_history / blacklist<br/>seasonality / sources<br/>ai_credentials / ...]
    end

    subgraph "Service Layer"
        SVC_GRID[GridTradingService]
        SVC_BUDGET[BudgetCalculator]
        SVC_EXCH[ExchangeService]
        SVC_AI_OPT[AIGridOptimizer]
        SVC_SNAP[AccountSnapshotService]
        SVC_COIN[CoinReviewService]
    end

    subgraph "Trading Engine"
        MBM[MultiBotMonitor<br/><small>multi_bot_monitor.py</small>]
        TEV2[TradingEngineV2<br/><small>trading_engine_v2.py</small>]
        subgraph "Engine Modules"
            SIG[SignalProcessor]
            BUY[BuyExecutor]
            SELL[SellExecutor]
            PERPS_EX[PerpsExecutor]
            PM[PositionManager]
            OL[OrderLogger]
            TS[TrailingStops]
        end
        TC[TradingClient<br/><small>trading_client.py</small>]
        OV[OrderValidation]
        PREC[Precision]
    end

    subgraph "Strategy Layer"
        S_GRID[GridTradingStrategy]
        S_IND[IndicatorBasedStrategy]
        S_STAT[StatisticalArbitrage]
        S_SPAT[SpatialArbitrage]
        S_TRI[TriangularArbitrage]
    end

    subgraph "Exchange Clients"
        BASE[ExchangeClient ABC]
        CADAP[CoinbaseAdapter]
        BBADAP[ByBitAdapter]
        MT5C[MT5BridgeClient]
        PGUARD[PropGuardClient<br/><small>safety decorator</small>]
        PAPER[PaperTradingClient]
        DEXC[DexClient]
        FACTORY[Factory]
    end

    subgraph "Coinbase API Modules"
        CB_AUTH[auth.py]
        CB_BAL[account_balance_api.py]
        CB_MKT[market_data_api.py]
        CB_ORD[order_api.py]
        CB_PERP[perpetuals_api.py]
        CB_PUB[public_market_data.py]
    end

    subgraph "ByBit Modules"
        BB_CLIENT[ByBitClient<br/><small>pybit + asyncio.to_thread</small>]
        BB_WS[ByBitWSManager<br/><small>equity / position / ticker</small>]
    end

    subgraph "Core"
        AI_SVC[AIService]
        COND[Conditions]
        INDCALC[IndicatorCalculator]
        IND_MOD[Indicators<br/><small>ai_spot_opinion / bull_flag<br/>risk_presets</small>]
        CACHE[Cache]
        ENC[Encryption]
        CFG[Config]
        DB[(PostgreSQL)]
    end

    subgraph "Price Feeds"
        PF_AGG[Aggregator]
        PF_CB[CoinbaseFeed]
        PF_DEX[DexFeed]
    end

    R_BOTS --> SVC_GRID
    R_BOTS --> MBM
    R_POS --> TEV2
    R_TRADE --> TC
    R_ACCT --> SVC_EXCH

    MBM --> S_GRID & S_IND & S_STAT & S_SPAT & S_TRI
    S_GRID --> COND & INDCALC
    S_IND --> COND & INDCALC
    INDCALC --> IND_MOD
    TEV2 --> SIG --> BUY & SELL & PERPS_EX
    TEV2 --> PM & OL & TS
    BUY & SELL --> TC
    TC --> OV --> PREC
    TC --> FACTORY

    SVC_EXCH --> FACTORY
    FACTORY --> CADAP & BBADAP & MT5C & PAPER & DEXC
    PGUARD -.->|wraps| BBADAP & MT5C
    CADAP --> CB_AUTH & CB_BAL & CB_MKT & CB_ORD & CB_PERP & CB_PUB
    BBADAP --> BB_CLIENT
    BB_WS -.->|real-time state| PGUARD
    BASE -.->|interface| CADAP & BBADAP & MT5C & PAPER & DEXC & PGUARD

    MBM --> PF_AGG
    PF_AGG --> PF_CB & PF_DEX

    S_GRID -.-> AI_SVC
    SVC_AI_OPT --> AI_SVC
    SVC_COIN --> AI_SVC
    AI_SVC --> ENC

    SVC_GRID --> DB
    SVC_SNAP --> DB
    TEV2 --> DB
```

---

## 3. Frontend Layers

```mermaid
graph TB
    subgraph "Pages (9 routes)"
        P_DASH[Dashboard /]
        P_BOTS[Bots /bots]
        P_POS[Positions /positions]
        P_HIST[History /history]
        P_PORT[Portfolio /portfolio]
        P_NEWS[News /news]
        P_CHART[Charts /charts]
        P_SET[Settings /settings]
        P_LOGIN[Login]
    end

    subgraph "Contexts (global state)"
        CTX_AUTH[AuthContext]
        CTX_ACCT[AccountContext]
        CTX_BRAND[BrandContext]
        CTX_THEME[ThemeContext]
        CTX_NOTIF[NotificationContext]
        CTX_VIDEO[VideoPlayerContext]
        CTX_READER[ArticleReaderContext]
    end

    subgraph "Page Hooks"
        H_BOTS[useBotsData<br/>useBotMutations<br/>useValidation]
        H_POS[usePositionsData<br/>usePositionMutations<br/>usePositionFilters]
        H_CHART[useChartsData<br/>useChartManagement<br/>useIndicators]
        H_NEWS[useNewsData<br/>useNewsFilters<br/>useTTSSync / useSeenStatus]
    end

    subgraph "API Layer (services/api.ts)"
        API[Axios Instance<br/>+ Auth Interceptor]
        API_MODS[botsApi / positionsApi<br/>accountApi / marketDataApi<br/>settingsApi / orderHistoryApi<br/>+ 11 more modules]
    end

    subgraph "Backend (:8100)"
        BE[FastAPI<br/>serves API + SPA]
        WS[WebSocket /ws]
    end

    P_BOTS --> H_BOTS
    P_POS --> H_POS
    P_CHART --> H_CHART
    P_NEWS --> H_NEWS

    H_BOTS & H_POS & H_CHART & H_NEWS --> API_MODS
    API_MODS --> API --> BE

    CTX_AUTH -.->|provides auth state| P_DASH & P_BOTS & P_POS & P_HIST & P_PORT & P_NEWS & P_CHART & P_SET
    CTX_ACCT -.->|provides account| P_DASH & P_BOTS & P_POS & P_PORT
    CTX_NOTIF -.->|order fills| P_POS & P_DASH
    CTX_NOTIF --> WS
```

---

## 4. Trading Flow

```mermaid
sequenceDiagram
    participant MBM as MultiBotMonitor
    participant PF as PriceFeed Aggregator
    participant STRAT as Strategy
    participant AI as AIService
    participant TEV2 as TradingEngineV2
    participant SIG as SignalProcessor
    participant BUY as BuyExecutor
    participant TC as TradingClient
    participant OV as OrderValidation
    participant EX as ExchangeClient
    participant PG as PropGuard<br/>(prop firms)
    participant API as Exchange API<br/>(Coinbase / ByBit / MT5)
    participant PM as PositionManager
    participant DB as PostgreSQL
    participant WS as WebSocketManager

    loop Every check interval
        MBM->>PF: get_prices(pairs)
        PF-->>MBM: prices
        MBM->>STRAT: check_signals(bot, prices)
        alt AI Strategy
            STRAT->>AI: get_recommendation(pairs, context)
            AI-->>STRAT: decision + confidence + allocation%
        else Indicator Strategy
            STRAT->>STRAT: evaluate_conditions(candles)
        end
        STRAT-->>MBM: signals[]
    end

    MBM->>TEV2: process_signal(signal, bot)
    TEV2->>SIG: evaluate(signal, bot, account)
    SIG->>SIG: calculate_budget(bot, account)
    SIG->>OV: validate_order(size, product)
    alt Valid Order
        SIG->>BUY: execute(product, size, price)
        BUY->>TC: buy(product, size, price)
        TC->>EX: place_order(params)
        alt Prop Firm Account
            EX->>PG: preflight_check(drawdown, spread, vol)
            PG-->>EX: pass/block
        end
        EX->>API: place_order (REST)
        API-->>EX: order_id
        EX-->>TC: result
        TC-->>BUY: fill
        BUY->>PM: create_position(fill)
        PM->>DB: INSERT Position + Trade
        BUY->>WS: broadcast(order_fill)
    else Below Minimum
        SIG->>DB: log rejection reason
    end
```

---

## 5. Data Model

The codebase has 65 SQLAlchemy models across 6 PostgreSQL schemas (auth, trading, reporting, social, content, system — introduced in v2.132.0 migration `068_domain_schemas.py`). The ERD below shows the core entities with their relationships, plus model groups for the remaining categories.

```mermaid
erDiagram
    User ||--o{ Account : "has many"
    User ||--o{ AIProviderCredential : "has many"
    User ||--o{ BotTemplate : "has many"
    User ||--o{ UserSourceSubscription : "subscribes to"
    User ||--o{ TrustedDevice : "trusts"
    User ||--o{ Settings : "has many"
    User ||--o{ EmailVerificationToken : "has tokens"
    User ||--o{ RevokedToken : "revoked JWTs"
    User ||--o{ UserContentSeenStatus : "tracks seen"
    User ||--o{ UserArticleTTSHistory : "TTS history"
    User ||--o{ UserVoiceSubscription : "voice prefs"

    Account ||--o{ Bot : "has many"
    Account ||--o{ OrderHistory : "has many"
    Account ||--o{ AccountValueSnapshot : "daily snapshots"
    Account ||--o{ AccountTransfer : "deposits/withdrawals"
    Account ||--o| PropFirmState : "has one (prop)"
    Account ||--o{ PropFirmEquitySnapshot : "equity history"

    Bot ||--o{ Position : "opens"
    Bot ||--o{ BotProduct : "trades"
    Bot ||--o{ AIBotLog : "logs decisions"
    Bot ||--o{ ScannerLog : "logs scans"
    Bot ||--o{ IndicatorLog : "logs indicators"

    Position ||--o{ Trade : "has trades"
    Position ||--o{ PendingOrder : "has pending"
    Position ||--o{ Signal : "triggered by"

    ContentSource ||--o{ UserSourceSubscription : "subscribed by"
    ContentSource ||--o{ NewsArticle : "produces"
    ContentSource ||--o{ VideoArticle : "produces"

    NewsArticle ||--o{ ArticleTTS : "has audio"

    User ||--o{ ReportGoal : "has goals"
    ReportGoal ||--o{ ExpenseItem : "has expenses"
    ReportGoal ||--o{ GoalProgressSnapshot : "tracks progress"
    ReportSchedule ||--o{ ReportScheduleGoal : "includes goals"
    ReportSchedule ||--o{ Report : "generates"

    User {
        int id PK
        string email
        string hashed_password
        bool is_active
        bool email_verified
        bool mfa_enabled
        string mfa_method
        string totp_secret_encrypted
        bool terms_accepted
    }

    Account {
        int id PK
        int user_id FK
        string name
        string exchange
        string account_type
        string api_key_encrypted
        bool is_default
        string prop_firm
    }

    Bot {
        int id PK
        int account_id FK
        string name
        string strategy
        string status
        json trading_pairs
        float budget_percentage
        int max_concurrent_deals
    }

    Position {
        int id PK
        int bot_id FK
        string product_id
        string status
        string side
        float total_base_acquired
        float total_quote_spent
        float average_buy_price
    }

    Trade {
        int id PK
        int position_id FK
        string trade_type
        float price
        float amount
        float quote_amount
    }

    PendingOrder {
        int id PK
        int position_id FK
        string order_id
        string order_type
        string side
        float price
        float size
        string status
    }
```

### Model Groups (65 models total)

| Group | Count | Models |
|-------|-------|--------|
| **Core Trading** | 11 | User, Account, Bot, BotProduct, Position, Trade, Signal, PendingOrder, OrderHistory, BotTemplate, BotTemplateProduct |
| **Content** | 8 | NewsArticle, VideoArticle, ContentSource, UserSourceSubscription, ArticleTTS, UserVoiceSubscription, UserArticleTTSHistory, UserContentSeenStatus |
| **Reports** | 6 | Report, ReportGoal, ReportSchedule, ReportScheduleGoal, ExpenseItem, GoalProgressSnapshot |
| **Market/Logs** | 6 | MarketData, BlacklistedCoin, MetricSnapshot, AIBotLog, ScannerLog, IndicatorLog |
| **Auth/RBAC** | 9 | Settings, AIProviderCredential, EmailVerificationToken, RevokedToken, TrustedDevice, Group, Role, Permission, ActiveSession |
| **Account Tracking** | 4 | AccountValueSnapshot, AccountTransfer, PropFirmState, PropFirmEquitySnapshot |
| **Social/Games** | 10 | Friendship, FriendRequest, BlockedUser, GameResult, GameResultPlayer, GameHistoryVisibility, GameHighScore, Tournament, TournamentPlayer, TournamentDeleteVote |
| **Chat** | 4 | ChatChannel, ChatChannelMember, ChatMessage, ChatMessageReaction |

---

## Authentication Flow

1. User submits email/password to `POST /api/auth/login`
2. Backend verifies bcrypt hash
3. **If MFA enabled**: check for trusted device token
   - If valid trusted device: skip MFA, issue tokens directly
   - If no trusted device: return `mfa_required=true` with short-lived `mfa_token` (5-min JWT)
   - **TOTP MFA**: User enters 6-digit code from authenticator app
   - **Email MFA**: Backend sends 6-digit code via AWS SES; user enters it
   - Optional: "Remember this device for 30 days" checkbox stores a `device_trust_token`
   - Trusted device record saved in DB with device name, IP, and geolocation (city, state, country)
4. **If MFA not enabled**: issue JWT access + refresh tokens directly
5. **Email verification**: New accounts must verify email before full access
5. Frontend stores tokens in `localStorage` via `AuthContext`
6. Every API request includes `Authorization: Bearer {token}` via Axios interceptor
7. Backend `get_current_user` dependency validates JWT on protected routes (signature, expiry, JTI revocation check, `tokens_valid_after` check)
8. On 401 response, frontend attempts token refresh before logout; queues concurrent requests during refresh
9. On first login, `RiskDisclaimer` modal requires terms acceptance

### Token Revocation

- **Logout** (`POST /api/auth/logout`): Revokes the current access token's JTI in the `revoked_tokens` table — the token cannot be reused
- **Password change/reset**: Sets `user.tokens_valid_after` to `utcnow()` — all tokens issued before this timestamp are rejected, forcing re-login on all sessions
- **Revocation check**: `get_current_user()` and `refresh_token()` both check JTI against `revoked_tokens` table and `iat` against `user.tokens_valid_after`
- **Cleanup**: Background task prunes expired revoked tokens daily (tokens past their JWT expiry don't need revocation records)

### MFA Management

- Users enable/disable MFA from Settings > Account Security
- **TOTP MFA**: QR code (backend-generated PNG) + manual key entry + verification code
- **Email MFA**: 6-digit code sent via AWS SES to verified email
- Disable: requires current password + verification code
- Trusted devices: viewable and revocable from Settings (device name, location, date added)
- TOTP secrets encrypted at rest with MultiFernet (AES-128-CBC + HMAC-SHA256) with key rotation support
- Email verification required for new accounts
- Password reset via email link (time-limited token)

### Rate Limiting & Abuse Prevention

- **Login**: 5 attempts per 15 minutes, tracked by both IP and email address (rotating IPs can't bypass)
- **MFA verification**: 5 attempts per 5 minutes per mfa_token (prevents brute-forcing 6-digit codes)
- **Forgot-password**: 3 per IP per hour + 3 per email per hour
- **Signup**: 3 per IP per hour
- **Article content fetch**: 30 per user per hour (external fetches only; cache hits are free)
- **Nginx layer**: Auth endpoints 5 req/min per IP, API endpoints 30 req/s per IP (with burst allowance)
- **Public endpoints**: 120 requests per 60 seconds per IP for unauthenticated endpoints (ticker, prices, candles, coin icons, version, brand) via ASGI middleware
- **Game WebSocket**: 30 messages per 10 seconds per user to prevent game room flooding
- All in-memory rate limiter dicts are pruned every 5 minutes to prevent unbounded growth

### Network Security (Nginx)

- **HSTS**: `Strict-Transport-Security: max-age=31536000; includeSubDomains` — browsers enforce HTTPS on subsequent visits
- **CSP**: `Content-Security-Policy` restricts script/style/connect sources to `'self'`, prevents XSS payload loading
- **Request size**: `client_max_body_size 10m` — prevents memory exhaustion from oversized POST bodies
- **WebSocket limits**: 5 connections per user max, 4KB message size limit, 300s idle timeout (client has auto-reconnect)
- **TLS**: TLS 1.2/1.3 only, ECDHE + AES-GCM + CHACHA20, HTTP→HTTPS redirect

### Timing-Safe Authentication

- Login endpoint runs bcrypt on a dummy hash when the email doesn't exist, equalizing response time with real password checks
- Prevents username enumeration via response timing side-channel

## Multi-Tenancy Model

- Multi-user platform with full data isolation between users
- `User` -> `Account` -> `Bot` -> `Position` hierarchy enforces data isolation
- Each user has their own encrypted exchange credentials, AI provider keys, and settings
- All API routes require JWT authentication and scope queries to the authenticated user
- Shared resources (news, market data, prices) are fetched once and served to all users
- Bot processing uses parallel execution (Semaphore(5)) with per-task exchange client isolation via contextvars

## Background Task Scheduling

As of v2.126.0, background tasks use a **tiered scheduler architecture** managed by `scheduler.py` (APScheduler `AsyncIOScheduler`) rather than hand-rolled `while True / asyncio.sleep` loops.

### Tier 1 — asyncio.create_task (real-time trading)

These tasks require sub-second responsiveness and run as persistent asyncio tasks:

| Task | Interval | Purpose |
|------|----------|---------|
| MultiBotMonitor | Per-strategy | Core bot loop: parallel price monitoring and strategy signal dispatch (Semaphore(5)) |
| LimitOrderMonitor | 10s | Check pending limit orders for fills |
| OrderReconciliationMonitor | 60s | Auto-fix orphaned positions with missing fill data |
| MissingOrderDetector | 5min | Detect unrecorded orders from exchange |
| PerpsMonitor | 60s | Sync perpetual futures positions with exchange state |
| PropGuardMonitor | 30s | Background equity monitoring for prop firm accounts |

### Tier 2 — APScheduler near-realtime

Near-realtime jobs that tolerate scheduling overhead, managed by APScheduler:

| Task | Interval | Purpose |
|------|----------|---------|
| AutoBuyMonitor | 10s | Convert stablecoins to BTC when thresholds exceeded |
| RebalanceMonitor | 30s | Portfolio rebalance trigger monitoring |
| ReportScheduler | 15min | Check for due report schedules and generate reports |
| TransferSync | Daily | Sync deposit/withdrawal transactions from Coinbase |
| AccountSnapshotCapture | Daily | Capture account value snapshots for historical charts and goal progress |
| BanMonitor | Daily | Banned IP monitoring with geo-lookup enrichment (country, ISP, city) |

### Tier 3 — APScheduler batch

Infrequent background jobs with no real-time requirement, all managed by APScheduler:

| Task | Interval | Purpose |
|------|----------|---------|
| ContentRefreshService | News: 30min / Videos: 60min | Fetch fresh news articles and YouTube videos |
| DomainBlacklistService | Weekly | Domain-level blocking refresh for sources that block our IP |
| DebtCeilingMonitor | Weekly | Check for new US debt ceiling legislation |
| CoinReviewScheduler | 7 days | AI-powered coin status review and categorization |
| TradingPairMonitor | Daily | Sync trading pairs, remove delisted pairs from bots |
| DecisionLogCleanup | Daily | Remove old AI decision logs |
| FailedConditionCleanup | 6h | Remove noise indicator condition logs |
| FailedOrderCleanup | 6h | Remove old failed order records |
| RevokedTokenCleanup | Daily | Remove expired entries from revoked_tokens table |
| ReportCleanup | Weekly | Remove generated reports older than 2 years |
| SessionCleanup | Daily | Expire stale active sessions and delete old inactive session records |
| RateLimitAttemptCleanup | Hourly | Remove expired rate limit attempt records from database |
| InMemoryCacheCleanup | 5min | Sweep all in-memory caches to prevent unbounded growth |

All tasks are cancelled gracefully during the `shutdown` event. The `ShutdownManager` ensures no orders are mid-execution before allowing shutdown.

### Resilience Patterns

- **Circuit Breaker** (Coinbase API): After 5 consecutive failures, the circuit opens and rejects requests for 60 seconds, then allows a single probe request (half-open state) before fully recovering
- **SSRF Protection**: All user-supplied URLs are validated against internal/private/loopback/link-local addresses and the AWS metadata endpoint before fetching
- **Bounded fire-and-forget tasks**: Background tasks that spawn fire-and-forget coroutines track them in bounded sets to prevent unbounded memory growth
- **Cache size caps**: Coin icon cache, price cache, and other in-memory caches enforce maximum entry counts with LRU or TTL eviction

---

## Phase 3 Seam Modules

Five modules were introduced as explicit swap seams to prepare for a future multi-process / microservice split, without requiring any current callers to change:

| Module | Introduced | Purpose |
|--------|-----------|---------|
| `scheduler.py` | v2.126.0 | `APScheduler AsyncIOScheduler` managing all non-realtime background jobs; replaces hand-rolled `while True / asyncio.sleep` loops |
| `event_bus.py` | v2.127.0 | In-process pub/sub event bus for domain events (`order.filled`, `bot.started`, etc.); designed to swap to NATS or Redis pub/sub without caller changes |
| `services/broadcast_backend.py` | v2.128.0 | `BroadcastBackend` protocol + `InProcessBroadcast` + `RedisBroadcast`; Phase 3 multi-process WebSocket fan-out seam |
| `services/credentials_provider.py` | v2.130.0 | `CredentialsProvider` protocol seam for future credentials microservice extraction |
| `registry.py` | v2.131.0 | `ServiceRegistry` injection point for four backend abstractions: `event_bus`, `broadcast`, `rate_limiter`, `credentials` |
