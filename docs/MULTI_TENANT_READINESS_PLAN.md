# Multi-Tenant Readiness Plan

> Research brief, 2026-10-01. Full-Rust migration status and route ledger live in `parity/route_ledger.json`; the phased code/architecture work list lives in `docs/SCALABILITY_PHASES.md`. Note: an early draft assumed Cognito — the repo uses self-hosted JWT; corrected below.

Correction to premise: there is **no Cognito in the repo** (zero hits in `backend/app`, `backend-rs/src`, `deployment`, `frontend/src`, docs). Auth is self-hosted JWT (`jose`, `backend/app/auth/dependencies.py`, mirrored in `backend-rs/src/auth.rs`) + TOTP/email MFA, RBAC via `auth.users/groups/roles/permissions`. Plan below assumes that reality.

## 1. Ready vs single-tenant-by-assumption

Already multi-tenant-ready:
- Schema is user/account-scoped: `auth.users` → `trading.accounts(user_id)` → `bots(user_id, account_id)` → `positions(user_id, account_id, bot_id)`, with compound indexes (`ix_positions_account_status_closed`, `ix_trades_position_timestamp`, `ix_pending_orders_*` in `backend/app/models/trading.py`). `MULTI_USER_AUDIT_PLAN.md` records the scoping fixes as DONE.
- Exchange clients per account: `get_exchange_client_for_account(account_id)` + `_exchange_client_cache: dict[int, …]` (`backend/app/services/exchange_service.py`); `CredentialsProvider` protocol ready for extraction.
- WS fan-out already bridged for multi-process: `BroadcastBackend` protocol + `RedisBroadcast`, wired at startup with `ws:*` pub/sub subscriber (`backend/app/main.py:371-420`); `WebSocketManager` is user-keyed with `MAX_CONNECTIONS_PER_USER=5`.
- Rate-limit abstractions: `RateLimitBackend` protocol (`Postgres`/`Redis` impls, `backend/app/auth_routers/rate_limit_backend.py`), per-user buckets, login/signup/MFA limits table.
- Rust web is stateless: `AppState = {settings, PgPool, brand, version}` only (`backend-rs/src/state.rs`); JWT verified per request (`backend-rs/src/auth.rs`).
- Split roles exist: `PROCESS_ROLE=web|trader|combined`, pool shares per role (`backend/app/server_resources.py`), separate systemd units (`deployment/zenithgrid-web.service`, `-trader.service`).
- Audit base: `realmoney_audit.py` (real-order JSON lines), `OrderHistory` permanent ledger, sharing audit (`models/sharing.py`), `exit_provenance`.

Single-tenant assumptions, ranked by unwind pain:
1. **One global trading leader** (`zenith:trading-leader`, `services/trading_leader.py`) — one trader owns ALL tenants. Sharding this means partitioning the monitor/scheduler/stream; most painful.
2. **One global market stream + REST budget** (48 req/min canonical shared by repair/parity/replay, `market_stream/lifecycle.py`, `rest_budget.py`) — per-tenant pairs all draw from one quota.
3. **APScheduler `MemoryJobStore`** (`monitor/scheduler.py:21` — Redis store tried, rejected due to pickling) + in-process loops (limit-order 10s, reconcile 60s, perps 60s, propguard 30s) scanning all bots.
4. **In-process state remnants**: `user_rate_limit._buckets` dict, `PublicEndpointRateLimiter._ip_timestamps`, Rust `ratelimit.rs` static `BUCKETS`, `_exchange_client_cache`, indicator/candle caches — memory grows per account/bot; each web replica has its own.
5. **Single `ENCRYPTION_KEY`** for every tenant's exchange secrets (`config.py:251`, `encryption.py` MultiFernet) — one compromise hits all.
6. **Single Postgres/Valkey, one DB, no partitioning** — biggest growers: `trades`, `order_history` (immutable ledger), `positions`, `ai_opinion_log`, telemetry.

## 2. Vertical headroom (numbers from code)

- DB pools auto-derive from `pg max_connections` (`server_resources.py`); split mode gives web 18%+8%, trader 20%+4%. Headroom = raise `max_connections` + RAM.
- Trader monitor concurrency is dynamic but capped (split-trader caps 2 bot / 2 pair). Cost per cycle ≈ bots × pairs × (indicator CPU + REST calls + optional AI call, default bot check 300s).
- Per account: one cached exchange client (httpx conns) + optional Bybit WS manager (`bybit_ws.py` registry keyed by `account_id`).
- First binding constraint is the **shared 48/min stream REST budget** and Coinbase public-REST quota as bots/pairs grow — not CPU.
- WS: 5 conns/user; TTS pool 2 threads; single uvicorn per role (8100/8101).

## 3. Horizontal blockers (priority order)

1. Leader lease → fix: shard leases (`zenith:trading-leader:{shard}`), partition bots by tenant. WHEN: ~10 tenants or monitor cycle > check intervals. Now: keep.
2. In-process WS/rate-limit state → fix: finish porting `user_rate_limit.py` + public limiter + Rust buckets to Redis (broadcast already done). WHEN: with 2nd web replica (~10 tenants). Now: do the user-limiter port (small).
3. APScheduler memory store → fix: one scheduler role + per-job distributed lock via existing lease primitive. WHEN: with 2nd trader. Now: document which jobs must run once.
4. Valkey single-node → fix: managed Valkey/ElastiCache. Keys are mostly rebuildable globals (`zenith:market-stream:*`) + few per-account telemetry + leader key. WHEN: memory pressure or HA SLA. Now: nothing.
5. Postgres single-node → fix: read replica first (separate read pool + `read_database_url` already exists — one-line swap), then partition. WHEN: replica at slow queries (~10–30 tenants); partitioning at 100+.
6. Sticky sessions → not needed for REST (stateless JWT); WS affinity only until Redis fan-out is verified across replicas. WHEN: test 2 webs soon (cheap).

## 4. Security gaps (ranked)

1. Single global `ENCRYPTION_KEY` — no per-tenant secret isolation.
2. No systematic cross-tenant isolation tests — `backend/tests/` has no tenant/isolation file (only `test_main_single_user_mode`, `test_rate_limiters`); audit-plan fixes are unverified by dedicated tests.
3. No per-tenant trading quotas — one tenant's bots can consume the global 48/min budget; auth buckets exist but no per-tenant order/AI-spend fairness.
4. Self-hosted JWT = you own rotation (revocation infra exists: `revoked_tokens`, `tokens_valid_after`; startup refuses default secret — good) but no KMS/HSM.
5. Money-movement audit is file-based (`backend/logs/real_money_trades.log`) on one host — needs DB-backed immutable per-tenant ledger before real multi-tenant money.
6. Paper/real separation is flag + code discipline (`is_paper_trading` checks scattered in `accounts_query_router.py`) — needs one choke point review.

## 5. HA: SPOFs by blast radius

1. Single host — everything dies. Cheapest: off-host backup copy + restore drill (backup timer exists: `zenithgrid-db-backup.*`). No standby host yet.
2. Postgres single node — all data. Mitigation: backups now, replica later.
3. Valkey single node — lease flap → fail-closed `os._exit(70)`: trading halts safely, no bad trades. Acceptable; systemd restarts + watchdog (`zenithgrid-watchdog.*`) cover it.
4. Tunnel/nginx single ingress — remote access only. Tunnel auto-reconnects; nothing to build.
5. Single trader — trading stops (safe). Covered by `Restart=on-failure`.
Do NOT build: multi-AZ failover, active-active traders.

## 6. Do-NOT-build-yet (triggers)

- k8s → trigger: deploy-frequency/team pain; systemd suffices.
- Service splits (creds/broadcast already abstracted as protocols) → trigger: measured independent-scaling need.
- DB sharding/partitioning → trigger: `order_history`/`trades` in tens of millions or p95 breach.
- Multi-region → trigger: paying cross-region users + latency SLA.
- Per-tenant KMS keys → trigger: first real-money multi-tenant user (design before, build then).
- Valkey Cluster/Sentinel → trigger: memory > box or HA SLA.
- Sharded trader → trigger: cycle time > min check interval or ~10 tenants.

Phases: **Now** — Redis-port the user/IP limiters, add per-router cross-user tests, backup-restore drill, per-tenant fairness on the REST budget, single paper/real choke point. **~10 tenants** — 2nd web, read replica, scheduler single-owner locks. **100+** — shard trader, partition tables, per-tenant keys, managed Valkey.