# Rust Backend Migration Plan

Status: **planning** (branch `feature/rust-backend`, cut from `main` at v3.54.1).
The Python backend as of this cut is preserved on `archive/python-backend-v3.54.1`.
The first release served by the Rust backend is tagged **v4.0.0**.

## Goal and non-negotiables

Replace the FastAPI/SQLAlchemy backend with Rust with **zero loss of backend
feature set**. "Feature set" is defined mechanically, not by memory:

1. **Every HTTP/WebSocket route** in the Python app (398 route decorators at the
   cut; the committed `/openapi.json` snapshot is the list) exists in Rust with
   the same path, method, auth requirement, request shape, response shape, and
   error shape (`{"detail": ...}`, same status codes).
2. **Every scheduled job** (24 APScheduler jobs, plus the Tier-1 monitors in
   `main.py`) has a Rust equivalent with the same cadence and role ownership
   (`web` / `trader` / `combined`).
3. **Every trading decision** (strategies, indicators, sizing, soft ceiling,
   DCA/safety orders, grace SOs, adaptive rebalancer, TP/SL/TSL, slippage
   guard) produces the same output for the same inputs: parity is proven
   against golden files and a live shadow run, not asserted.
4. **Same data, no migration of state**: Rust reads/writes the existing
   PostgreSQL schemas (`auth`, `trading`, `reporting`, `social`, `content`,
   `system`) and the same Valkey keys. Existing sessions, JWTs (HS256),
   bcrypt password hashes, and Fernet-encrypted exchange credentials keep
   working with no user action.
5. **Frontend unchanged**: the React app must not be able to tell which
   backend answered. It is the final acceptance test.
6. **Never two traders**: the Rust trader honors the same token-checked
   `zenith:trading-leader` lease, so Python and Rust traders can never trade
   at once, on one host or during cutover.

## Inventory at the cut (v3.54.1)

| Area | Python LOC | Notes / Rust counterpart |
|---|---:|---|
| `services/` | 39.0k | Business logic; ported per domain alongside its routes |
| `market_stream/` | 20.2k | Coinbase WS, candle repair, shadow journal, route ownership leases. Largest single subsystem; `tokio-tungstenite` |
| `routers/` + `*_routers/` | 27.3k | `axum` handlers |
| `trading_engine/` | 7.8k | Order execution, position management |
| `strategies/` | 7.6k | 15 strategy families incl. DSL interpreter, arbitrage, grid |
| `exchange_clients/` + `coinbase_api/` | 9.6k | Coinbase Advanced (ES256 JWT, hand-rolled on `reqwest`), Bybit (hand-rolled, replaces `pybit`), DEX (`alloy`, replaces `web3`), MT5 bridge, paper trading, prop guard |
| `indicators/` | 5.4k | Ported by hand (not a generic TA crate) so math and warm-up match exactly |
| `monitor/` | 4.4k | Multi-bot monitor, scheduler, batch analyzer |
| `models/` | 2.8k | 70 tables → `sqlx` row structs (compile-time checked queries) |
| news, ai_team, backtesting, automation, price_feeds, seeds, utils | ~11k | See library table below |
| **Total** | **137k** in 448 files | 449 test files, ~10.3k tests |

### Library mapping

| Python | Rust | Risk |
|---|---|---|
| FastAPI / uvicorn / pydantic | `axum`, `tokio`, `serde`, `validator` | Low. JSON float and datetime formatting must match (naive-UTC ISO strings, no `Z`) |
| SQLAlchemy async + asyncpg | `sqlx` (Postgres) | Medium. SQLite dev mode is dropped: dev uses Postgres (see decisions) |
| redis.asyncio | `fred` or `redis-rs` | Low |
| APScheduler | Own `tokio` interval tasks, UTC-only | Low. The v3.54.1 timezone bug is designed out |
| python-jose (HS256), passlib/bcrypt, Fernet, pyotp, qrcode | `jsonwebtoken`, `bcrypt`, `fernet`, `totp-rs`, `qrcode` | Low. All formats compatible |
| pandas / numpy / ta | Plain `Vec<f64>` or `polars`; hand-ported indicators | **High for parity**: rolling-window order of operations must match |
| anthropic / openai / google-generativeai | `reqwest` clients against the HTTP APIs | Low–medium |
| boto3 (SES, S3) | `aws-sdk-sesv2`, `aws-sdk-s3` | Low |
| httpx / aiohttp / websockets | `reqwest`, `tokio-tungstenite` | Low |
| feedparser | `feed-rs` | Low |
| **trafilatura** (article extraction) | No equivalent | **Decision needed** |
| **edge-tts** | Reimplement the WS protocol, or sidecar | **Decision needed** |
| **fpdf2** (PDF reports) | `printpdf` / `typst` | Medium. Report layout parity needs a visual check |
| Pillow | `image` | Low |
| psutil | `sysinfo` | Low |

## Strategy: strangler, not big-bang

Both backends run side by side against the same Postgres and Valkey. nginx
(`/etc/nginx/conf.d/zenithgrid.conf`) routes each path prefix to Python
(`:8100`) or Rust (`:8200`), so every step is a one-line routing change that
can be reversed. Python stays the owner of anything not yet proven in Rust.

```
Cloudflare Tunnel → nginx :80 ─┬─ /api/<ported prefixes>  → rust-web  :8200
                               ├─ /api/* (everything else) → py-web    :8100
                               └─ /ws                      → owner of the WS phase
trader role: exactly one of { py-trader :8101, rust-trader :8201 } holds zenith:trading-leader
```

### Parity harness (built first, used by every phase)

- **Route ledger**: a generated table of all 398 routes with status
  `python-only` / `both-verified` / `rust-only`. CI fails if a route
  disappears. It must reach 100% `both-verified` before v4.0.0.
- **Black-box contract suite**: the Python test suite's HTTP-level tests are
  re-pointed at a base URL, and a new pytest suite runs against *either*
  backend. The same tests pass on both, so the tests are the spec.
- **Response differ**: in staging, mirror real (read-only) requests to both
  backends and diff the JSON bodies. Every diff is a bug or a documented
  divergence.
- **Engine golden files**: record inputs and outputs (candles, config,
  positions → signal, sizing, orders) from the Python engine for every
  strategy and indicator across historical data. The Rust engine must
  reproduce them bit-for-bit, or within a documented epsilon where float
  summation order legitimately differs.
- **Shadow trading**: the Rust engine evaluates the same live closes as
  Python and logs its would-be decisions; diffs are alerts. It places no
  orders.

## Phases

Each phase ends with its routes/jobs at `both-verified`, nginx pointed at
Rust, and a one-line rollback.

0. **Foundations**: Cargo workspace in `backend-rs/`: config from the same
   `.env` (including the multi-line EC key), `sqlx` pool against the
   existing schemas, Valkey client, auth middleware (JWT, sessions, revoked
   tokens, rate limits), `/api/health` with `version` from git tags and
   `process_role`. Also: CI (fmt, clippy `-D warnings`, tests), the route
   ledger, the contract suite skeleton, and an `openapi.json` snapshot
   committed from the Python app.
1. **Read-only web routes**: system/changelog, news reading, prices,
   account/position/bot *views*. Lowest risk; builds out the shared JSON and
   serialization conventions.
2. **Non-trading writes**: auth flows (login, 2FA, sessions, password reset
   via SES), users/friends/social, settings, reports (incl. PDF), alerts,
   blacklist/categories, admin.
3. **Web-role and cleanup jobs**: content jobs, cleanup jobs, account
   snapshots, report scheduler, ban monitor, coin review, delist-risk
   classifier. Move them one job at a time, with the Python copy disabled
   in the same change.
4. **Exchange clients**: Coinbase, Bybit, DEX, MT5 bridge, paper, and prop
   guard, verified against recorded HTTP fixtures plus paper-account smoke
   runs. Bot/position CRUD routes move here too, since they call the
   clients.
5. **Indicators → strategies → trading engine** in shadow mode: golden files
   first, then a live shadow on all accounts with daily diff reports.
   Includes rebalancer, adaptive budgets, soft ceiling, and order
   validation/precision.
6. **Market stream**: WS ingestion, candle repair, route ownership, and the
   shadow work journal, first in shadow behind the existing Valkey fences.
7. **Trader cutover**: paper demo accounts (7/8/9) first, then the stream
   canary, then real account 1. Rollback is stopping the Rust trader and
   starting the Python trader (the lease guarantees exclusivity).
8. **Decommission**: remove the Python services from
   `run-zenithgrid-local.sh`, hand schema ownership to `sqlx` migrations
   (baseline = the live schema at that point), update
   CLAUDE.md/DEPLOYMENT.md/architecture docs, then tag **v4.0.0**.

## Rules while the migration runs

- **Schema ownership stays with Python migrations** (`backend/migrations/`,
  `update.py`) until phase 8, so there is a single migration authority.
- **New backend features during the migration**: each one must land in the
  owner of its route/job; if both exist, it lands in both with a parity
  test. (See the open decision on a feature freeze.)
- **Python stays deployable** from `main` throughout. Releases continue as
  v3.x; nothing on this branch is tagged until v4.0.0.
- **Do not push the `v4.0.0` tag early.** Prod reads the highest tag from
  `git tag --sort=-version:refname` after fetching origin, so a stray v4.0.0
  would show as "latest" on the live v3 app.
- Money math keeps `f64` for parity. Moving to `rust_decimal` is a separate,
  deliberate post-v4 change.

## Decisions needed from Louis

1. **Sidecars allowed?** trafilatura (article extraction) and edge-tts have
   no Rust equivalent. Options: (a) a tiny Python worker behind an internal
   HTTP call, which keeps the feature set exact; (b) Rust reimplementations,
   which carry an extraction-quality risk; (c) other services.
2. **Dev database**: drop the SQLite dev mode and use Postgres everywhere
   (recommended; `sqlx` compile-time checks want one dialect).
3. **Feature policy during migration**: full freeze on new backend features,
   or dual-implementation with parity tests (slower, but keeps shipping).
4. **Where Rust is built**: on fedora.local inside `zenith-box`, or cross-
   compiled on the Mac and shipped as a binary artifact (fits the existing
   off-host frontend release pattern).
5. **Order of phases 5–7 vs. value**: if performance of the market stream
   is the main motivation, phase 6 can be pulled forward (after phase 0/4)
   since it runs behind existing Valkey fences.

## Sizing (relative, not dates)

Roughly: phase 0 ≈ 5%, phases 1–3 ≈ 30%, phase 4 ≈ 10%, phase 5 ≈ 25%,
phase 6 ≈ 20%, phases 7–8 ≈ 10% of total effort. The trading engine and
market stream are ~45% of the risk and effort combined and are where the
parity harness pays for itself.
