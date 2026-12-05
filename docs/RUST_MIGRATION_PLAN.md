# Rust Backend Migration Plan

Status: **execution in progress** (updated 2026-11-29). v4 work happens on
`main` (the v4 trunk); prod keeps shipping v3 tags from `release/v3.x` (see
CLAUDE.md "Release Lines").
Production host moves for the Rust web and stream services follow the
[production host switch checklist](PRODUCTION_HOST_SWITCH.md); this plan
tracks the Rust feature and parity work itself.
The original Python baseline was tag `v3.54.1`; current Python and Rust
production versions are recorded in `docs/HANDOFF.md`. The first release served
by the Rust backend is tagged **v4.0.0**.

Latest production state and the Rust stream readiness gate are tracked in
[`docs/HANDOFF.md`](HANDOFF.md). As of 2026-11-21 production is on fedora.local
(Lightsail was deleted that day). Rust web runs on fedora again since the 2026-11-22
activation (after a 130/130 live parity check); the current Rust version is the highest
deployed `rust-*` tag (`ls ~/ZenithGrid-rs/current` on fedora). The Rust shadow stream
`zenithgrid-stream-rs` is running, enabled and started by the activation script, and never trades.
For current route numbers, see the summary in `parity/route_ledger.json`; the paragraph below is
HISTORICAL snapshot (2026-10-24, Lightsail, not current): Lightsail ran Python `v3.63.36` and Rust web
`rust-0.9.45`; the Python web/trader and Rust web are active, while Rust stream
was inactive. At 21:34 all three health endpoints returned HTTP 200 and
v3.63.36. Fedora was stopped. The route ledger then had 401 entries including
one non-API route: 306 of 400 API routes were Rust-served and parity-covered
(76.5%), and 94 remained Python-only. This route percentage does not measure
scheduled-job or trading-engine migration.

At the earlier 22:19 UTC production sample, warmup was 32.0% (1,043/2,372
required series ready) with 107 gap series. An account-scoped query found no
trade row on any account since the 19:46 trader start. The trader used 92% CPU
and about 1.30 GiB RSS while guest CPU steal was 46%; health showed 11/30 stale
bot cycles, a 526.8-second maximum cycle duration, and 7.51-second current
event-loop lag (18.604 seconds maximum). Production performance and trading
recovery are not established.

Durable candle history remains a data-loss risk: its 20,000-row buffer was
full, with 529,137 evictions, 179 deadline hits, 6 write failures, and 1,117
seconds since a complete drain. Buffer evictions are not counted by the
`write_dropped` metric. Do not restart the trader until the backlog has been
safely persisted or recovered.

The Rust trusted incremental checkpoint planner now has an uncommitted
candidate on `perf/rust-checkpoint-bounded-window-rebased`. It borrows
CandleStore history, validates only its trusted boundaries, uses bounded
suffixes for shapes 1/3/4, and binary-searches the shape-5 anchor. Public saves
retain strict full-history validation; full sends and fallback/heal paths keep
O(H) encoding. Rust unit operation counts and checkpoint parity tests pass, but
the candidate had not been merged, released, or deployed at the time of writing (dated
2026-10; production then ran the Python `v3.63.37` trader, which is no longer current). See
[`docs/RUST_PERF.md`](RUST_PERF.md) for the reproducible operation counts and the open
benchmark gap (the old Lightsail host is DORMANT).

The Python Shape-5 checkpoint change from `b152d8b9` is included in the
reviewed and tagged `v3.63.37` release (`894458c2`), but that release is not
deployed. The separately reviewed Rust parity commit `829a15cc` remains outside
the release and is not merged to `main`. Rust workspace tests, formatting, and
Clippy passed for that commit. Keep Rust stream paused until shared REST
ownership is verified, G1's >=99.5% OHLCV agreement over 24h, G3's 48h paper
canary, and G4's rollback drill pass. None of these gates is replaced by Rust
web health or route parity alone. Do not claim the Rust migration or production
performance objective complete. See
[`docs/STREAM_CUTOVER_PLAN.md`](STREAM_CUTOVER_PLAN.md) for cutover criteria.

## Goal and non-negotiables

Replace the FastAPI/SQLAlchemy backend with Rust with **zero loss of backend
feature set**. "Feature set" is defined mechanically, not by memory:

1. **Every HTTP/WebSocket route** in the Python app (see the route count in `parity/route_ledger.json`; at the
   cut; the committed `/openapi.json` snapshot is the list) exists in Rust with
   the same path, method, auth requirement, request shape, response shape, and
   error shape (`{"detail": ...}`, same status codes).
2. **Every scheduled job** (24 APScheduler jobs, plus the Tier-1 monitors in
   `main.py`) has a Rust equivalent with the same cadence and role ownership
   (`web` / `trader` / `combined`).
3. **Every trading decision** (strategies, indicators, sizing, soft ceiling,
   DCA/safety orders, grace SOs, adaptive rebalancer, TP/SL/TSL, slippage
   guard, exchange-market validation, and delisted-pair handling) produces the
   same output for the same inputs: parity is proven against golden files and a
   live shadow run, not asserted.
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
| SQLAlchemy async + asyncpg | `sqlx` (Postgres) | Medium. SQLite dev mode dropped: Postgres everywhere (decision 2) |
| redis.asyncio | `fred` or `redis-rs` | Low |
| APScheduler | Own `tokio` interval tasks, UTC-only | Low. The v3.54.1 timezone bug is designed out |
| python-jose (HS256), passlib/bcrypt, Fernet, pyotp, qrcode | `jsonwebtoken`, `bcrypt`, `fernet`, `totp-rs`, `qrcode` | Low. All formats compatible |
| pandas / numpy / ta | Plain `Vec<f64>` or `polars`; hand-ported indicators | **High for parity**: rolling-window order of operations must match |
| anthropic / openai / google-generativeai | `reqwest` clients against the HTTP APIs | Low–medium |
| boto3 (SES, S3) | `aws-sdk-sesv2`, `aws-sdk-s3` | Low |
| httpx / aiohttp / websockets | `reqwest`, `tokio-tungstenite` | Low |
| feedparser | `feed-rs` | Low |
| **trafilatura** (article extraction) | Python sidecar at v4.0.0 → native Rust extractor post-v4 | Medium (extraction quality) |
| **edge-tts** | Python sidecar at v4.0.0 → native Rust WS client post-v4 | Low–medium |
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

- **Route ledger**: a generated table of all routes (`parity/route_ledger.json`) with status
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
   `process_role`. Also: a Postgres dev/test fixture replacing SQLite for
   both backends, the Mac cross-compile plus release activate script, CI (fmt, clippy `-D warnings`, tests), the route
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
   classifier, and the stateful delisted-pair monitor. Move them one job at a
   time, with the Python copy disabled in the same change.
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
- **New backend features during the migration**: dual-implemented with a
  parity test wherever both backends own the path (decision 3).
- **Python stays deployable** from `main` throughout. Releases continue as
  v3.x; nothing on this branch is tagged until v4.0.0.
- **Coinbase public REST limits are shared by host IP, not by process.** A
  Python stream and Rust shadow stream have independent local budget objects;
  their configured maxima must be coordinated as one aggregate or only one
  process may warm history at a time. The 2026-10-24 Lightsail cutover recorded
  three 429s while both warmers ran; pausing Rust shadow stopped new 429s and
  reduced Python warmup gaps. Rust shadow stays paused until an aggregate
  budget/ownership plan is in place.
- **Market validity is part of trading parity.** The restored bots requested
  Coinbase product IDs returning 400/404 during Lightsail warmup. Rust has a
  stable-pair buy preflight, but no full port of Python's stateful
  `delisted_pair_monitor` was found in `backend-rs/src`; port product-catalog
  validation and delisted-pair retirement before Rust owns trader execution.

- **Do not push the `v4.0.0` tag early.** Prod reads the highest tag from
  `git tag --sort=-version:refname` after fetching origin, so a stray v4.0.0
  would show as "latest" on the live v3 app.
- Money math keeps `f64` for parity. Moving to `rust_decimal` is a separate,
  deliberate post-v4 change.

## Decisions (Louis, 2026-09-24)

1. **Python sidecars are allowed as a bridge, not a destination.**
   trafilatura (article extraction) and edge-tts ship as a small internal
   Python worker behind an HTTP call, so v4.0.0 keeps the feature set
   exact. Each sidecar is tracked debt with its own **native-Rust
   replacement** (see "Post-v4 roadmap"). A sidecar is retired only when
   the Rust version passes the same parity corpus.
2. **SQLite dev mode is dropped.** Dev and tests use PostgreSQL 16 on both
   backends; `sqlx` compile-time query checks target that single dialect.
   The Python side keeps SQLite only until phase 0 lands a Postgres dev
   and test fixture, then removes it.
3. **Dual implementation with parity tests; no freeze.** While a route,
   job, or engine path exists in both backends, every new feature or
   behavior change lands in **both**, in the same release, with a parity
   test (contract test for routes, golden file for engine math). A path
   only Python owns lands in Python and joins the port backlog. After
   v4.0.0, **v3.x is abandoned except for security fixes**; all feature
   work moves to v4.x+.
4. **Build on the Mac, ship the artifact.** Cross-compile
   `x86_64-unknown-linux-gnu` release binaries on the Mac (`cargo zigbuild`
   or `cross`), then rsync to `~/ZenithGrid/backend-rs/releases/vX.Y.Z/` on
   fedora and activate with a symlink swap. This mirrors the existing
   off-host frontend release (`activate-frontend-release.sh`), and rollback
   is swapping back. This may move to on-host or CI builds later; keep the
   build script host-agnostic.

## Post-v4 roadmap

- **Native Rust helpers** (replace the sidecars, each parity-gated):
  - Article extraction: a readability-style extractor (e.g. building on
    `readability`/`scraper`), validated against a stored corpus of real
    news pages whose trafilatura output is the expected result.
  - TTS: native client for the Edge read-aloud WebSocket protocol
    (`tokio-tungstenite`), validated by byte-comparing audio for a fixed
    phrase set and voice list.
  - Remove the sidecar process and its Python runtime from the host.
- **Money math**: evaluate `rust_decimal` for balances/sizing as a
  deliberate, separately-released behavior change.
- **Persisted candle history** (Louis, 2026-09-29 — FINAL, accepted):
  - Store: Postgres, one table keyed on (product, timeframe, start).
  - Window: the existing per-timeframe lookback plus the forming candle,
    derived from the same requirements builder warmup uses (no second
    copy of the numbers). Older rows trimmed on write; ~1M rows steady.
  - Resume: load the stored window, then fetch only the live edge since
    the newest stored candle plus in-window holes (existing repair path).
    Stored-but-out-of-window rows are skipped. Synthetic candles stored
    with their flag so resume reproduces identical state.
  - Writer/reader: trader is the sole writer; web never writes; the Rust
    trader reads the same tables on boot under parity.
  - Until phase 8 the schema is Python-owned, so the store's tables are
    designed Python-side with a Rust reader added under parity.
- **Horizontal service decomposition** (Louis, 2026-12-01 — direction recorded,
  details open): once the backend is Rust, break it into services that
  communicate across hosts so capacity scales horizontally — non-clashing
  multiples of a service running on multiple hosts as needed.
  - The clash problem is the core design constraint: today a single
    `zenith:trading-leader` lease guarantees one writer. Multiples need
    partitioned ownership, not a bigger lease. The natural shard key is
    already in the codebase: `account_id` (every balance, position, and
    budget path is account-scoped by hard rule). Shard leadership per
    account (or account group), with fencing tokens on every handoff so a
    stale shard owner cannot write.
  - Candidate service boundaries, split only when a boundary earns it
    (measurable load or independent deploy cadence, not upfront):
    market-data ingest, signal evaluation (stateless — scale freely),
    execution/order management (stateful, sharded), portfolio/accounting,
    AI opinions, web API/auth, scheduler and reporting.
  - Transport: start from what exists — Valkey streams already carry the
    market-stream protocol; keep streams for data plane, plain HTTPS for
    the control plane. Adopt NATS/gRPC only when Valkey shows a measured
    limit, not before.
  - The parity harness becomes the inter-service contract: today's
    Python-vs-Rust agreement tests are the shape of tomorrow's
    service-vs-service compatibility gates.
  - Explicitly not now: no decomposition work until v4 ships. When it
    starts, the first artifact is a shard-ownership design (fencing +
    failover), not new services.

## Refinements from execution

Decisions made while building phase 0 (2026-09-24/25), with reasons.

- **Parity is differential, not hand-written.** `parity/` runs each scenario
  against BOTH backends on fresh clones of one seeded database and asserts
  identical status, key headers (`content-type`, `www-authenticate`, security
  headers, `retry-after`, `content-disposition`), JSON body, and optionally the
  resulting table contents. Python runs in-process through httpx's ASGI
  transport (no lifespan, so no monitors/jobs/network); Rust runs as a
  subprocess. A mutation check confirmed a one-character Rust change turns the
  suite red.
- **Prod schema, not model schema.** The template DB is built from
  `parity/schema.sql`, a schema-only `pg_dump` of the live database, so both
  backends meet the exact prod schema (74 tables). Refresh it after any v3
  migration: `pg_dump --schema-only --no-owner --no-privileges`.
- **Route ledger is generated, never edited.** `parity/route_ledger.json`
  lists all 393 Python method+path routes. "rust" comes from probing the Rust
  server (its fallback marks unrouted requests with `x-zenith-unrouted`;
  bodies stay Starlette-identical), "covered" from `@pytest.mark.covers(...)`.
  The suite fails on a stale ledger, a ported route without a scenario, or a
  vanished Python route. Regenerate: `pytest parity --write-ledger`.
- **No-live-trading guard (Louis, 2026-09-25): tests in dev must never trade
  against a live account.** Enforced in `parity/safety.py`: credential
  variables are scrubbed and asserted absent, the database must be the
  throwaway parity cluster, and all non-loopback network is blocked
  in-process (tested). The seed holds no exchange keys (tested). When the
  engine is ported, Rust exchange clients take an injected transport and
  tests use fakes only.
- **`.env` parsing mirrors python-dotenv and never echoes values.** The prod
  `.env` has a multi-line EC key; `dotenvy` rejected it and printed the line.
  The replacement (`src/dotenv.rs`) was verified against the real prod file
  (identical 39 keys and value lengths vs python-dotenv, compared by
  length only). Errors report line numbers only.
- **Static musl binary.** Cross-built on the Mac with `cargo zigbuild
  --target x86_64-unknown-linux-musl` (rustls, no OpenSSL/glibc coupling), so
  it runs on the fedora host outside `zenith-box` and reaches Postgres at
  127.0.0.1:5433 over the shared host network.
- **Deploy topology.** `zenithgrid-rs.service` (user unit, `:8200`, reads the
  same `backend/.env`, `PROCESS_ROLE=web`). nginx `map "$request_method
  $uri"` generated from the ledger sends only verified routes to upstream
  `zg_rust`, whose backup server is Python `:8100`: if Rust is down, those
  requests fall back to Python. Rust responses carry `X-Zenith-Backend:
  rust`; activation verifies routing through nginx with it.
- **Rust releases are tagged `rust-X.Y.Z`** on the v4 line (`main`).
  `git tag --sort=-version:refname` ranks `v3.*` above `rust-*` (verified), so
  these tags never show as "latest" on the live v3 app. `v4.0.0` remains
  reserved for the release that makes Rust the backend. Lesson: the v3
  changelog took the lowest-sorting tag as its oldest boundary, so
  `rust-0.1.0` emptied it; v3.54.3 made every tag consumer filter to
  `vX.Y.Z` (`system_router.release_tags`). Any tool reading tags must do the
  same.
- **Live prod parity smoke gates every activation.** On the host,
  `live_parity.py` mints a short-lived token from prod's own `.env` (never
  leaves the host), replays every verified parameter-free GET against Python
  and Rust on real prod data, and fails the activation on any difference.
  The benchmark reuses it so authenticated routes are measured too.
- **Ship/activate/rollback.** `deployment/rust/ship-rust.sh rust-X.Y.Z` (Mac:
  clean tree at the tag; gates fmt, clippy `-D warnings`, cargo tests, the
  full parity suite; builds; uploads to `~/ZenithGrid-rs/releases/<tag>/`)
  then runs `activate-rust-release.sh` on the host: symlink swap
  (`current`/`previous`), restart only `zenithgrid-rs`, check the Rust
  version matches Python's, install the nginx map, `nginx -t` (restore on
  failure), reload, and verify routing. `--rollback` reactivates `previous`.

- **Bugs are fixed, never mirrored (Louis, 2026-09-25).** When a
  differential scenario exposes a v3 defect, fix it test-first in v3 on
  `release/v3.x`, then make Rust match the corrected behavior. Found so far:
  aware datetimes -> 500 (v3.54.7), negative pagination offsets -> 500
  (v3.54.8, with an app-wide guard test), a rejected candle-history
  replacement proving gap buckets through its repair window (fail-open,
  v3.55.1; found by the CandleStore differential golden), and a
  subscriptions frame that reveals a sequence gap re-confirming coverage
  (v3.55.2; found by the SourceGuard golden), and a repair batch failing
  outright when a live close landed during its REST fetch over a minute
  REST had filled as empty (v3.57.1; found by replaying stale repair fences
  in the pipeline golden).
- **The live comparator earns its keep (rust-0.6.0 shadow).** Its first run
  on prod found every mismatch in one minute: the minute the shadow started
  in, which Rust published from partial data. Python has four independent
  guards against exactly this (restart quarantine on restore, first
  observation on connect, subscribe-snapshot quarantine, startup first-live
  quarantine); all four plus sequence-gap reconnects are now ported
  (stream/source_guard.rs, pipeline restore) and golden-pinned.
- **Python's histories are canonical, not live (rust-0.7.0 comparison).**
  Scored on OHLCV only, raw live Rust candles agree with Python's stored
  candles ~34% of the time (1m/3m/5m); the rest differ in price/volume, and
  Python's carry trade_count 0. Python's CanonicalCloseFinalizer replaces
  each live close with Coinbase's REST candle (and fills REST-empty minutes
  synthetically), so live aggregation is only provisional. Parity therefore
  needs the REST side ported next: BoundedCandleBackfill (paged planning,
  tiered fair selection, coarse seeds, coverage proofs), the canonical close
  finalizer, repair coordination, and a REST budget shared politely with
  Python on the same IP (public candles are per-IP rate limited).
- **Canonical finalization in the shadow (rust-0.8.0).** The backfill
  planner, REST budget and finalizer ports are wired into `zenith-stream`:
  the finalizer runs in its own task (REST waits never stall frame
  handling), with the lifecycle owner split of a 48/min budget, so the
  shadow adds at most ~48 public-candle requests per minute beside
  Python's (Coinbase's public limit is per IP, far above both).
  `ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=0` turns it off.
  Canonical rollups only combine REST-proven minutes (the pipeline keeps
  Python's per-minute proof), which is what makes the shadow histories
  comparable with Python's; `compare_stream.py` measures it.

- **Live parity runs before routing (2026-09-25).** `rust-0.5.0` passed all
  seeded scenarios but the live smoke found 1-ULP float differences in
  prod JSONB (`safety_order_plan`): serde_json's default float parser is not
  correctly rounded. Fix: `float_roundtrip` feature + a seed row with the
  exact prod values. The smoke had run after the nginx switch, so the
  route served Rust for ~1 minute before rollback; activation now runs the
  smoke on :8100/:8200 directly *before* touching nginx and restores the
  previous binary on failure.
- **Decision D (Louis, 2026-09-25): the market stream becomes its own service,
  built directly in Rust** — no interim REST handback. Motivation, measured:
  after v3.54.4/5/9 removed the CPU pathologies, one Python event loop still
  cannot evaluate ~1,990 stream routes per candle close; evaluation fell
  ~1h40m behind real time. The Rust stream service is pulled ahead of the
  remaining route ports (see docs/MODULAR_SERVICES.md).

- **Memory (rust-0.5.2).** Static musl's allocator retained freed memory
  (RSS stayed ~458 MiB after a burst of 2.6 MB `/api/positions/` responses);
  mimalloc as the global allocator brings idle back to ~110 MiB. Measured on
  the prod host: peak 123 MiB at concurrency 1, 280 MiB at concurrency 8.
  Typed `Serialize` output replaced the per-request `Value` tree (did not
  change the peak: the tree was not the main cost). Follow-up: heap-profile
  why one 2.6 MB response needs ~100 MiB of working memory.

- **Cycle runner fails closed on configs it cannot evaluate (T-cycle-refuse-unsupported).** The offline cycle runner (`backend-rs/src/cycle_runner.rs`) never runs phase evaluation, so indicator-gated condition lists (`safety_order_conditions`, per-order `safety_order_overrides`), minimum-mode take-profit conditions, non-bidirectional base-order conditions, non-`indicator_based` strategy types, and AI/pattern evaluator conditions have no live counterpart in that flow. `run_cycle` emits an `error` intent (`kind: "unsupported"`, `detail` = the key) per affected (bot, product) instead of silently deciding. The runner is not trading-ready until phase conditions are wired into it; until then the refusal is the contract.

## Execution status

| Phase | Status | Evidence |
|---|---|---|
| 0 Foundations | **core complete; release gate open** | Rust server, configuration, dotenv, error/security middleware, health endpoints, parity harness, route ledger, safety guards, static musl builds, and activation scripts are in place. Rust web is deployed as `rust-0.9.45`; `v4.0.0` still waits for complete route/job/trading parity and decommission readiness. |
| 0 Auth | **done** | `get_current_user` / `require_superuser` / `require_permission` ported; 26 differential scenarios cover every branch (mutation-checked); `GET /api/auth/me` |
| 6 Stream (pulled forward, decision D) | **in progress; shadow paused** | Rust CloseFeed producer and Python ExternalSourceConsumer plus tests exist. A default-off Redis shared REST coordinator is implemented but has not been enabled or verified across both processes. Production Rust stream is inactive; Python remains the sole trading executor. At 22:19 the trader used 92% CPU with 46% guest steal, warmup was 32.0% with 107 gap series, and the durable history buffer had 529,137 evictions with no full drain for 1,117 seconds. Keep Rust stream paused. Shared cross-process REST ownership, G1 24h OHLCV agreement, G3 48h paper canary, and G4 rollback drill remain blockers. `ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=0` disables both Rust REST repair and canonical finalization; it does not remove Python trader CPU work.
| Routes (phases 1–5) | **in progress** | The deployed `rust-0.9.45` nginx map sends 306 of 400 API route-ledger entries to Rust and all 306 are parity-covered (76.5%). The other 94 API routes remain on Python. This measures HTTP route coverage only; it does not mean scheduled jobs or live trading have moved. See `parity/route_ledger.json` and `docs/RUST_PERF.md`. |
| 5 Trading engine / exchange execution | **not cut over; priority for Rust completion** | `backend-rs` currently builds `zenith-server` and `zenith-stream`; there is no Rust trader binary. Golden-tested Rust indicator, strategy, sizing, and exit primitives are not yet the production decision/order path. The live trader and exchange execution remain Python. Add the missing stateful delisted-pair monitor and validate every exchange product before moving execution. |
| 7–8 | not started | |

## Open ToDos: complete the Rust trader and retire Python

The Rust web route count is not a measure of trader completion. These items
remain open; keep their order and acceptance evidence current as work lands.

### Runtime composition boundary (dev/test skeleton; no trading path)

The first `zenith-trader` increment is an inert, dev/test-only runtime
skeleton. Until Louis authorizes a trader handover, it has no production
systemd unit and is not activated in production. Before connecting to
Postgres or Redis, startup validates the environment, Redis endpoint, and
configured lease key; it refuses production settings, a production Redis
endpoint, or the canonical `zenith:trading-leader` key unless an explicit
handover flag is set (default off). Development uses a configurable,
clearly separate lease namespace; tests use a throwaway Redis namespace and
never the canonical key. The dev lease uses the same token-checked
acquire/renew/release implementation. Contention, renewal failure, lease
expiry, or token loss fences the dev worker and makes it exit non-zero.
Shutdown stops workers before releasing its test lease. This skeleton
schedules no decisions and has no order or exchange-write path.

A later read-only shadow runner is separate from the trader skeleton. It has no
lease-acquisition capability, does not connect to Redis for trading ownership,
and cannot submit orders. It may read account-scoped state and emit comparison
intents only; it takes no lease and must not contend for the production lease
while Python owns trading.

When decision work is added, one account-scoped evaluation cycle composes the
existing modules in this order:

1. **Load and validate state.** Use `trader_state_loaders` for bots, open
   positions, and open orders with an explicit `account_id`; orders must
   continue to satisfy both their position and bot account joins. Load bounded
   persisted candle history through the history reader. Reject incomplete or
   contradictory identity rather than filling gaps from another scope.
2. **Resolve the route.** Build the dispatcher's scoped positions from those
   rows and call `evaluate_scoped_intent` with account, bot, and product
   identity. It routes a matching open position to the existing DCA/exit
   evaluator and refuses ambiguous scope. Only a confirmed no-position route
   can proceed as a new entry.
   The one-shot runtime also refuses more than one fully matching open row.
   Dispatcher-level duplicate handling remains a follow-up if multiple open
   positions per bot and product become legitimate; do not select the first
   row by database order in that case.
3. **Admit and size a new position.** Under the per-bot admission lock,
   `decide_new_position` owns the existing ceiling and post-admission gates
   and claims a `CeilingReservations` slot. `allocate_budget` computes the
   quote budget from already loaded, account-scoped balances and positions;
   the runtime must not reimplement its split/full/grace formulas. A blocked
   or failed path releases its reservation. A shadow-only decision releases
   its slot immediately after intent emission (and on emission failure), since
   no execution step will consume it. A future authorized execution path must
   own and release any reservation it retains.
4. **Authorize intent.** Construct `check_pretrade` inputs from the validated
   catalog and exact intent/cap authorities for this same account, product,
   currency, and side. Any absent or mismatched authority refuses. The gate
   approves a candidate for submission; it does not submit an order. The
   runtime skeleton has no submission step.

The dispatcher, sizing helpers, gate, and reservation map remain pure or
in-memory components; none is a complete runtime or an execution authority by
itself. Any paper-execution work is a separate reviewed phase with its own
atomicity, idempotency, and account-isolation tests. Live exchange transport
is outside this runtime skeleton. A separately reviewed and Louis-authorized
handover may enable the production lease only after Python has released it;
the token-checked lease remains the single-trader fence and the two traders
must never run concurrently. Until then, Python remains the only trader and no
Rust process may execute an intent or acquire its production lease.

### Shadow decision runner (design; T-rust-shadow-decision-runner)

Implementation status (2026-10-27): the runner invokes the canonical
`evaluate_account_bot_product` core for each attributed open-position pair
and stores its intent in the existing Signal journal record. The
`T-rust-shadow-captured-close` slice replaces the entry-price neutral mark with
the newest fresh, validated, closed ONE_MINUTE candle from
`stream::candle_history_reader::load_history_windows`; a missing or stale
frame fails closed, with no entry-price fallback. Signal/indicator inputs
remain empty and available balance remains zero, so this is not a full live
signal or sizing parity sample. The parity differ excludes journal records
carrying explicit `snapshot_source` provenance before pairing; their
account/day scope is still validated. Full signal generation, scoped balance,
and order-intent composition remain future work.

Read-only decision emitter for paper demo accounts **7, 8, 9 only**. It runs
the exact composition order above (loaders → dispatcher → decide → budget →
gate) per account, bot, and product, and appends `DecisionRecord`s (schema
v1) to the `shadow_diff` journal — one record per applicable category per
evaluated pair (`signal`, `sizing`, `exit`, `order_intent`). Python stays the only trader: the
runner writes nothing to the database, opens no orders, holds no lease, and
connects to no Redis at all (candle history is Postgres-read via
`stream::candle_history_reader::load_history_windows`; current price is the
newest closed close). It refuses `ENVIRONMENT=production` before connecting,
exactly like the skeleton.

Data source: the runner connects only to a development database restored
from a snapshot/copy (same schema and account ids 7/8/9); it never connects
to the production database. That is what makes the refusal coherent — in
production there is nothing for it to read, and in development the paper demo
accounts exist in the snapshot. An explicit read-only production mode is
rejected: it would widen the production blast radius for a shadow observer.
The snapshot restore scrubs/nulls the `trading.accounts` secret columns
(`api_private_key`, wallet material, RPC credentials) on the dev machine —
"secrets are never selected" alone is not the barrier between a restored
copy and a dev laptop.

Per account in {7, 8, 9}:
1. Load with `trader_state_loaders::{load_bots, load_open_positions,
   load_open_orders}` filtered by that `account_id` (plain `SELECT`, never
   `FOR UPDATE` — nothing is written, so no row lock is ever needed), with
   every transaction `SET TRANSACTION READ ONLY` (as `candle_history_reader`
   does). A test asserts an `INSERT` through the runner's pool fails.
2. Per active bot × product with a candle window: `DecisionConfig::from_config`
   over the bot's `strategy_config`, then
   `engine::strategy::intent::evaluate_scoped_intent` with the same
   signal-data/inputs construction the `strategy_intent_dispatch` golden
   tests pin.
3. The dispatcher routes first, and every candidate intent passes the common
   `check_pretrade` (the merged composition gate applies to all intents, not
   just new entries): a DCA intent is a BUY — it flows through sizing
   (`allocate_budget` with `position = Some`) and the gate into `order_intent`
   records, exactly like a base entry. An exit intent maps to `exit` records
   (reason/trigger); an exit that requires an order passes the same gate into
   `order_intent`. No intent bypasses the gate.
4. No open position: `decide_new_position` claims a ceiling slot on admission
   and the runner releases it on every path, including after emission —
   blocked, failed, gated, and emitted alike — so a shadow cycle never holds
   a reservation past its own pair.
5. `allocate_budget` from the already-loaded account balances and positions
   (no formula reimplementation), then `check_pretrade` against a
   `ValidatedCatalog` (`trader_product_catalog::validated`) and
   `OrderMinimums` (`order_validation`) with the exact intent and exact cap.
6. Per evaluated pair the runner appends one record per applicable category:
   `signal` always (intent or block reason); `sizing` + `order_intent` when
   approved through the gate; `exit` when the dispatcher routes to an exit.

Journal append is a new `shadow_diff::journal` writer alongside the reader:
the cycle's records are built in memory, then a single `write_all` + fsync
per account cycle (or temp file + atomic rename), under an `O_EXCL`
lock file (two concurrent manual runs refuse rather than interleave).
`write_all` can still write a prefix then error, so on any write error the
appender truncates back to the pre-cycle length (unit-tested with a failing
writer) — and a durability-barrier (`fsync`) failure rolls back too, so a
reported failure never leaves bytes behind for a retry to duplicate —
best-effort, since the truncation itself can fail: a failed
rollback marks the journal INVALID (surfaced in the error, unit-tested with
a failing rollback) and it must be rebuilt all the same. A process crash
mid-write is likewise outside that recovery, so `load_journal` keeps
rejecting any corrupt line and a torn journal must be rebuilt (delete +
rerun the cycles), never used as evidence. The runner
writes its own journal file, passed to
`load_journal`/`diff_day` as the Rust side — no `DecisionRecord` schema
change (the Python side stays a read-only DB query).

First artifact scope: emission/shape, not oracle parity. The current
`load_python_day` reads executed trades, order history, and closed positions
(lifecycle outputs), not per-pair evaluator inputs — Rust current-DB-state /
newest-closed-candle evaluation would compare different inputs and lifecycle
events, so strict positional payload equality against that cannot establish
decision parity. The v1 runner proves emission shape (well-formed records,
right categories, reservation hygiene, account scoping). True oracle parity
is a follow-up: capture one shared snapshot (evaluation inputs, config, and
timestamp) and run both pure evaluators against it.

Account scoping is structural: the runner accepts only account ids 7/8/9
(hard-coded allowlist) and checks `is_paper_trading` via a new
`trader_state_loaders::load_paper_flag` with an explicit column list —
`SELECT id, is_paper_trading FROM trading.accounts WHERE id = $1`
(no `SELECT *`, no secret columns); anything else refuses before loading. A
test asserts that SELECT names no secret column (`api_private_key`, wallet
material, RPC credentials). Secrets are never selected and never logged.

Acceptance for the later implementation (test-first, throwaway PG + golden
fixtures, no live wiring): signal/sizing/exit/order_intent records for a
seeded paper account; a second paper account untouched; a non-paper / outside
7-8-9 account refused; the reservation map observed directly after emission
success AND after a forced emission failure (journal write made to fail) —
the bot's slot count returns to its pre-cycle value in both cases, so a
leaked reservation cannot hide behind the self-reported `released` flag;
`ENVIRONMENT=production` refuses; the runner's pool rejects writes. The
production-refusal and never-opens-Redis items are subprocess tests of the
real runner binary with sentinel listeners (a refused environment exits
before connecting; a run against a sentinel Redis address never dials it).
Non-goals: scheduling (manual one-shot first), execution, paper-trading
writes, live accounts.

### Rust trader ownership

- [ ] **Wire the pure Rust intent dispatcher into the runtime.** The pure
  dispatcher routes a matching open position through the existing DCA evaluator
  first, then falls through to the existing exit evaluator when no safety order
  executes. Its scoped selector requires account, bot, product, and open status;
  scoped dispatch returns no action for incomplete request scope or a
  potentially open row with ambiguous identity (including a missing or empty
  product on the matching account and bot), so it cannot fall through to a base
  entry. It still has no database or runtime caller. At runtime wiring, compose
  base-entry admission and position budget with the existing
  `decide_new_position` and `allocate_budget`
  helpers, and load/filter positions with the account-scoped database query.
  This dispatcher remains limited to the indicator-based long spot strategy;
  shorts, perps, and runtime state propagation stay open. Then connect the
  golden-tested indicators, strategy evaluation, sizing, exits, rebalancer,
  adaptive budgets, soft ceiling, order validation/precision, and stateful
  delisted-pair monitor into a single Rust trading path. Differential golden
  tests must cover each production strategy and edge case; the stateful product
  monitor must validate the complete enabled exchange product catalog before it
  can authorize execution.
- [ ] **Build a database-backed Rust trader runtime.** Add a `zenith-trader`
  binary/service that loads account-scoped bots, positions, orders, and
  persisted candle history; runs the required schedules and monitoring loops;
  publishes health and per-bot progress; drains safely on shutdown; and uses
  the token-checked `zenith:trading-leader` lease. Prove that lease loss fails
  closed and that Python and Rust cannot trade concurrently.
- [ ] **Finish safe paper exchange execution.** Start with the documented
  allowlisted paper account and one indicator-based spot pair. Implement
  account-row locking and an atomic transaction for paper balances, positions,
  trades, and order identity/idempotency. Match Python behavior with recorded
  fixtures and tests for insufficient balance, duplicate/replayed execution,
  partial/failed writes, and cross-account isolation. Do not add signed live
  order transport to this first slice.
- [ ] **Pre-canary: index `trading.trades (order_id)`.** The paper replay lookup
  is an O(T) sequential scan without it: measured on a 101k-row copy of
  `parity/schema.sql`, the replay query full-scans `trades` (cost 2918), and an
  index on `(order_id)` — `(order_id, position_id)` covers the join too —
  brings it to 8.44. Python's `buy_executor._find_existing_stable_buy_trade`
  uses the same unindexed join, so one index serves both backends. Owner: next
  free coder, assigned by the orchestrator before any canary. The migration
  is `backend/migrations/113_trades_order_id_position_index.py`, discovered
  and run by `update.py`; the production migration uses the
  pg_dump-plus-stop-writers protocol.
- [ ] **T-canonical-pnl-both-backends: canonical lifetime close percentage.**
  `sell_bookkeeping._accumulate_close_totals` and its Rust port
  `engine::position_state::accumulate_close_totals` reconstruct the lifetime
  cost basis as `received - exit_fees - profit`, which cancels catastrophically
  for a plain full close at large magnitudes (spent 1, received 1e22 stores 0.0
  where the step formula returns 1e24). For the no-prior plain close only, store
  the step percentage the sell path already computes
  (`pnl_service.calculate_realized_spot_profit`, basis `spent + entry_fees`);
  partial and dust closes keep the reconstruction untouched. Regenerate
  `parity/golden/exec_helpers.json` from Python (`gen_exec_helpers.py`, never
  hand-edited), pin the `(1, 1e22)` and `(3, 1e16)` vectors in both backends,
  and add a matching non-finite guard to both backends (Rust
  `accumulate_close_totals` currently has none; it mirrors Python). The Python half is a
  `release/v3.x` change with its own tag and a forward-merge to `main`; the Rust
  half follows on `main` against the regenerated goldens.
- [ ] **Prove engine shadow parity.** Run Rust decisions alongside Python on
  all eligible accounts and produce daily, account-scoped diffs for signals,
  sizing, exits, and order intent. Resolve every unexplained mismatch before
  paper execution canary.
- [ ] **Unblock the Rust market stream.** Establish shared cross-process REST
  budgeting and ownership; meet G1's 24-hour OHLCV agreement; complete G3's
  48-hour paper canary and G4 rollback drill. Keep Rust stream inactive until
  all gates pass and Python warmup/history recovery is safe.
- [ ] **Run the Rust paper trader canary.** Progress through paper demo
  accounts 7/8/9, one exact account/bot scope at a time. Verify account
  isolation, order idempotency, fresh candle/evaluation telemetry, persisted
  history recovery, and rollback to Python after each stage. Do not start
  development-created bots.
- [ ] **Run a gated live canary.** Only after paper canaries and production
  readiness gates pass, move real account 1 through a reviewed Rust canary.
  Confirm fresh trades and per-bot progress, error/latency budgets, durable
  history, and tested rollback before expanding ownership.

### Finish the backend migration

- [ ] **Move scheduled and stateful backend jobs.** Port the remaining web-role,
  cleanup, reporting, snapshot, ban, coin-review, and content jobs individually;
  for each, prove behavior and disable its Python copy in the same release.
- [ ] **Port remaining API routes.** Bring the 94 Python-only routes in the
  current route ledger to parity, updating the ledger and differential
  contract coverage. Keep route coverage separate from trader and job status.
- [ ] **Replace Python-only sidecars.** Implement native Rust article
  extraction and Edge TTS clients, pass their stored-corpus/audio parity
  suites, and remove trafilatura, edge-tts, and their Python runtime from the
  host.
- [ ] **Decommission Python and release v4.0.0.** Transfer schema ownership
  to `sqlx` migrations from a captured live-schema baseline; remove Python
  backend services from service definitions and deploy scripts; verify no
  Python backend or sidecar process remains; update architecture/deployment
  docs; then pass the full v4 release and rollback gates. Do not create a
  `v4.0.0` tag before this acceptance gate.

### Cross-cutting release gates

- [ ] For every new or shared financial path, prove `account_id` isolation for
  another account owned by the same user and an account owned by another user;
  run the multiuser-security review.
- [ ] For every behavior implemented in both languages, keep one authoritative
  calculation and test Python/Rust parity. Run critical-path, Rust formatting,
  clippy with warnings denied, full Rust tests, differential parity, registry,
  version, and release-line checks on the final source revision.
- [ ] **Known intentional parity divergence — order validation scale range.**
  `order_validation::validate_order_size` returns an explicit fail-closed `Err`
  for finite amounts outside rust_decimal's 28-digit range (`1e-30`, `1e-300`,
  `5e-324`, `1e29`, `1e30`, `1e300`), where Python's `Decimal(str(x))` still
  returns a verdict (orchestrator decision #7812 on Sonnet's P2 finding #7811).
  **Intentional fail-closed; revisit if a real order size can reach it.**
  Pinned byte-for-byte — together with the in-range `-0.0` and `1.5e28` values
  that must keep exact parity — by
  `backend-rs/tests/order_validation.rs::amounts_outside_decimal_scale_fail_closed_and_differ_from_python`.
  NaN/`±inf` behaviour is unchanged and still matches Python; no live path is
  wired to Rust yet.
- [ ] Before any production cutover, prove backups/WAL recovery, healthy
  warmup, fresh trading telemetry, CPU and latency budgets, exclusive lease
  ownership, and a rehearsed rollback. A passing test suite or HTTP health
  response alone does not qualify production readiness.

## Sizing (relative, not dates)

Roughly: phase 0 ≈ 5%, phases 1–3 ≈ 30%, phase 4 ≈ 10%, phase 5 ≈ 25%,
phase 6 ≈ 20%, phases 7–8 ≈ 10% of total effort. The trading engine and
market stream are ~45% of the risk and effort combined and are where the
parity harness pays for itself.
