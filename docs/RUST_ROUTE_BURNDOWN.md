# Rust route burn-down (P1b classification — accepted with resolutions)

Status (2026-10-01): subagent draft reviewed; doubt resolutions + rollout
order below are the orchestrator's recommendations (Claude's C-023 order
adopted verbatim; SPA-denominator rule specified, implementation deferred
to the performance-trio branch because it needs a full parity regen).
Base: `origin/main` @ `234db0fc` (worktree `.claude/worktrees/p1b-burndown`, detached HEAD).
**Refresh 2026-11-01 (current ledger, supersedes the counts below where they differ):**
`parity/route_ledger.json` summary = 402 routes / 306 rust / 306 verified / 401 api_routes / 1 nginx_served.
Recounted from the `routes` array: 402 rows, 306 `rust:true`, **96 Python-only** (63 unpinned + 33 `pinned:true`).
The pinned flag is `PYTHON_ROUTED` in `parity/ledger.py` (33 entries). The 96 are listed in the
"Ledger refresh 2026-11-01" section at the end. The Python-only total is 96, not the 94 in the brief,
because the ledger now has 402 rows (the brief's 400 total is also stale).
Since the 2026-10-01 counts below: `GET /api/performance/summary`, `POST /api/performance/client`,
`GET /api/market-stream/health`, `GET /api/market-stream/warmup` and `GET /api/product-precision/{product_id}` are now rust-served
and are no longer Python-only. The bucket lists below still name them; treat those entries as done.

Ledger (2026-10-01 base, historical): `parity/route_ledger.json` summary = 394 routes / 329 rust / 329 verified;
recounted from the `routes` array: 394 rows, 329 `rust:true`, **65 not-yet-ported** (61 unpinned + 4 `pinned:true`). Split was accurate on that base.
Rule context: Phase 0 forbids permanent pins/stubs at 394/394 — the 4 current pins are staged-rollout pins (bucket iii), each with a removal plan below.
Update (trio delta, C-042 S1): the performance trio ported summary + client (331/394 rust-served), while `GET /api/performance/capacity` joined bucket (iii) as the 5th pin — Rust serves the identical shape for sandbox parity, but live traffic stays on Python so Python pool visibility never silently disappears while Python is the trading engine. Unpin condition: retire when the Python web process is retired.
Method: imported the worktree app (`backend/app/main.py`) with the backend venv, mapped 64/65 keys to endpoints
(SPA catch-all is registered conditionally in `main.py:837-853` only when `frontend/dist` exists, so it has no endpoint row),
then grepped each handler + one callee level for live-client markers (`get_exchange_client_for_account`, `get_coinbase_for_account`,
`CoinbaseClient`, `httpx`/`requests`/`urllib`, `ws_manager`, singletons, `trafilatura`/`edge-tts`/AI providers, Valkey/redis) — never guessed from the path name.

## Counts

- (i) portable now (pure DB/compute, no live exchange data): **3**
- (ii) client/state-dependent (needs a Rust live counterpart + live verification, stays python-side per HANDOFF hard rule): **58** (signed-client reads 19 / signed-client live-mutating 6 / public market REST 6 / other live-or-stateful 27)
- (iii) currently pinned (`PYTHON_ROUTED`, nginx exact-entry) with unpin plan: **5** (4 perps + capacity)
- Total not-yet-ported: **65** (329 + 65 = 394; trio delta serves 331 with capacity pinned)

## (i) Portable now (3)

- `GET /api/performance/summary` — In-process p50/p95 aggregates only (performance_metrics.py, thread-locked deques); no live data — Rust reports its own process state.
- `GET /api/performance/capacity` — SQLAlchemy pool + resource-plan snapshot (database.py get_pool_capacity_snapshot); no live data — Rust reports its own pool.
- `POST /api/performance/client` — Appends browser-reported timings to in-process ring, returns 204 (record_client_timings); write+read roundtrip is parity-provable.

## (ii-a) Signed-client reads — verify read-only on live, one batch at a time (19)

- `GET /api/account/portfolio` — get_account_portfolio_data merges owned live CEX accounts via get_coinbase_for_account (+per-account clients); HANDOFF-8 rollout list.
- `GET /api/accounts/{account_id}/portfolio` — Handler calls per-account Coinbase client directly; HANDOFF-8 rollout list.
- `GET /api/accounts/{account_id}/account-value-summary` — get_account_value_summary uses get_coinbase_for_account for live CEX legs (paper legs from DB).
- `GET /api/positions/page-summary` — Balances leg is get_account_balances = live exchange fetch; 2026-09-30 outage route (500-on-live emptied Balances box).
- `GET /api/accounts/{account_id}/rebalance-status` — Handler reads live balances via per-account Coinbase client (+paper leg); HANDOFF-8 rollout list.
- `GET /api/accounts/{account_id}/speculative-bucket` — Handler resolves holdings via per-account Coinbase client; HANDOFF-8 rollout list.
- `GET /api/accounts/{account_id}/dust-sweep-settings` — 124-line handler evaluates dust against live Coinbase balances (+paper leg); read path, no orders.
- `POST /api/accounts/{account_id}/link-perps-portfolio` — Links spot account to INTX perps portfolio (coinbase/INTX markers); HANDOFF-8 rollout list.
- `GET /api/account-value/reservations` — Handler calls get_exchange_client_for_account directly (bidirectional reservation calc over live balances).
- `POST /api/account-value/capture` — Thin wrapper over account_snapshot_service.capture_all_account_snapshots, which builds per-account clients (get_coinbase_for_account / get_exchange_client_for_account); writes DB snapshots.
- `GET /api/orderbook/{product_id}` — Handler calls get_exchange_client_for_account (per-account depth); account-scoped leg needs signed client.
- `GET /api/products` — Account-scoped leg uses get_exchange_client_for_account.list_products; system leg uses shared client (market_data_router.py:310-325).
- `POST /api/backtesting/run` — Docstring: 'Fetches historical candles from the exchange'; _prepare_backtest_inputs builds account client + get_candles.
- `POST /api/backtesting/optimize` — Same live-candle input path as /run (Cartesian sweep over fetched candles); compute itself is pure.
- `POST /api/backtesting/run-bull-flag-perps` — Same live-candle input path (BTC-USD proxy candles via account client); detector math itself is pure.
- `POST /api/test-connection` — Constructs a throwaway CoinbaseClient from caller-supplied creds; needs Rust client constructor, no stored keys.
- `POST /api/transfers/sync` — Thin wrapper over transfer_sync_service.sync_all_user_transfers: get_coinbase_for_account + get_accounts/get_deposit_withdrawals per account.
- `GET /api/dashboard` — Handler mixes live Coinbase reads with MultiBotMonitor singleton state; needs signed client AND monitor counterpart.
- `GET /api/status` — Handler mixes live Coinbase reads with MultiBotMonitor singleton state (same file as dashboard); needs both.

Live-verification note (group): after porting, compare each route's bytes vs Python on a **real account with live keys** (paper first where flagged in HANDOFF-8: balances + aggregate-value already re-ported onto `backend-rs/src/exchange.rs` batch 1; fee-summary landed 0.9.16/0.9.17 via `parity/test_exchange_reads.py` + `test_exchange_client.py` sandbox paths and recorded-response unit tests for success shaping). Until rolled out, `deployment/rust/live_parity.py` carves out the three budget fields. Exception: `page-summary` must additionally reproduce the Balances box after the 2026-09-30 outage (a 500-on-live port passed parity and emptied it) — sandbox-green is never sufficient.

## (ii-b) Signed-client writes — LIVE-MUTATING, verify on paper accounts only (6)

- `POST /api/account/sell-portfolio-to-base` — Background pcs.run_portfolio_conversion places conversion orders; task registry is process-local (init_task/add_task in handler).
- `POST /api/accounts/{account_id}/dust-sweep` — sweep_dust builds per-account client (get_coinbase_for_account) and runs execute_dust_sweep = live conversions.
- `POST /api/trading/market-sell` — Thin wrapper over execute_market_sell: clamps to live balance then submits a real market order (manual_trade_service.py).
- `POST /api/propguard/{account_id}/kill` — manual_kill builds account client (get_exchange_client_for_account) for best-effort live liquidation; result string unreproducible offline.
- `POST /api/automation/rules/{rule_id}/test` — Handler builds account client and runs evaluate_rule, which may EXECUTE the rule's trade action — evaluation is not side-effect-free.
- `POST /api/webhooks/tradingview` — Feeds alert through process_signal(), which can place real orders; token-in-body auth + in-process rate limiter have no Rust counterpart.

Live-verification note (group): no read-only check exists — exercise each on a **paper account** (place/cancel, kill, rule-fire, webhook with paper scope) and confirm exchange-side effects + response shaping vs Python before any real-account rollout.

## (ii-c) Public market REST — verify against live public endpoints (6)

- `GET /api/ticker/{product_id}` — Depends(get_coinbase): system creds, else PublicMarketDataClient — live public REST either way.
- `GET /api/prices/batch` — Same shared-client dep; bulk live quotes (bulk_prices_for_products).
- `GET /api/candles` — Same shared-client dep; 112-line handler over live public candles.
- `GET /api/coins` — Same shared-client dep; live product-universe read.
- `GET /api/market/btc-usd-price` — Same shared-client dep; single live quote.
- `GET /api/market/eth-usd-price` — Same shared-client dep; single live quote.

Live-verification note (group): diff vs live public Coinbase REST (or the Python route, which is a thin pass-through over the same shared client); sandbox parity can only prove validation/auth shaping.

## (ii-d) Other live/stateful counterparts — verify per route (27)

- `POST /api/sources/add` — 204-line handler gates on a live robots.txt fetch; a Rust copy skipping it would silently allow blocked sources.
- `POST /api/sources/check-robots` — Pure live-network robots.txt probe; no DB/compute half to port.
- `GET /api/coin-icons/{symbol}` — Live CoinCap fetch (httpx) + on-disk icon cache; needs Rust fetch+cache counterpart.
- `GET /api/news/article-content` — Thin wrapper over fetch_article_content (trafilatura live scrape); 2026-09-30 stub outage class — needs real Rust fetch.
- `POST /api/news/tts-sync` — edge-tts live synthesis (_generate_tts/_get_or_create_tts) + local cache; 2026-09-30 stub outage class.
- `POST /api/news/tts/prepare` — Same edge-tts prefetch path as tts-sync (audio_needed=False); same counterpart needed.
- `POST /api/blacklist/ai-review` — Thin wrapper over run_weekly_review → live AI provider (Claude/Gemini/OpenAI/Grok); Rust has no AI client.
- `POST /api/reports/preview` — Body is DB snapshots + local HTML/PDF (portable), but the default path calls generate_report_summary = live AI; port with AI counterpart or AI-off parity.
- `GET /api/seasonality` — get_seasonality_status → get_current_season → concurrent live fetch_fear_greed/fetch_ath_data/fetch_btc_dominance + shared season cache.
- `POST /api/seasonality` — Toggle writes DB settings + auto_manage_bots (DB), but enabling reads the same live season source; port with the source.
- `GET /api/seasonality/check-bot` — check_bot_allowed path performs live HTTP (requests.* marker in handler module); bot-gate answers depend on it.
- `GET /api/admin/users` — DB user list + ws_manager presence (is_online) + LIVE ip-api.com geo batch for Observer session IPs (_lookup_ip_geo_batch).
- `GET /api/friends/online` — DB friendships joined to ws_manager.get_connected_user_ids() presence; Rust has no WS/presence counterpart (phase 6).
- `GET /api/settings` — Reads the process-global settings singleton (+masked creds); the read half of the settings pair — port with POST.
- `POST /api/settings` — Superuser-only; Depends(get_coinbase) + update_env_file (.env write) + live-mutates in-process client creds; port with GET as a pair.
- `POST /api/monitor/start` — 10-line wrapper mutating the in-process MultiBotMonitor singleton; no Rust monitor counterpart.
- `POST /api/monitor/stop` — Same singleton mutation as start; same counterpart needed.
- `GET /api/system/shutdown-status` — Reads the in-process shutdown manager singleton; no Rust counterpart.
- `POST /api/system/prepare-shutdown` — Mutates the shutdown manager singleton (prepare_shutdown, 25 lines); same counterpart needed.
- `POST /api/system/cancel-shutdown` — Mutates the shutdown manager singleton (cancel_shutdown); same counterpart needed.
- `GET /api/system/pair-monitor/status` — Reads the in-process trading-pair-monitor singleton; no Rust counterpart.
- `POST /api/system/pair-monitor/sync` — Triggers pair sync over live Coinbase reads into the pair-monitor singleton (coinbase + pair_monitor markers).
- `GET /api/market-stream/health` — Returns trader-published health from Valkey (read_published_stream_health(await get_redis())); backend-rs has no Redis client.
- `GET /api/market-stream/warmup` — Same Valkey-published source as health (warmup quote); same client counterpart needed.
- `WS /ws` — 186-line websocket_endpoint terminating in ws_manager (presence, game rooms, live push); rust_serves() is always False for WS (phase 6).
- `GET /{full_path:path}` — SPA catch-all serving frontend/dist with safe-path resolution (main.py:837-853, registered only when dist exists); Rust is API-only by design.
- `GET /api/product-precision/{product_id}` — Reads product_precision.json, mutated at runtime by ensure_product_precision(); a Rust copy goes stale after every update.

Live-verification note (group): each needs its named Rust counterpart (live fetch, AI/synth client, Valkey client, WS/presence in phase 6, settings/credential ownership) AND a live check of the named behavior (rendered article/TTS audio, AI summary content, geo-enriched admin list, warmup numbers from a publishing trader); sandbox-green proves only the miss/empty path.

## (iii) Pinned routes with unpin plans (5)

All five are `PYTHON_ROUTED` (`parity/ledger.py`) + nginx exact-entry pins (`nginx_rust_map.shadowed_python_routes`, enforced by `test_ledger.py::test_client_dependent_routes_stay_python_side`-adjacent pin test). General rule per HANDOFF-8: roll out the signed client to one route at a time with live verification each (the fee-summary 0.9.16/0.9.17 trajectory), never just delete the key.

### `GET /api/perps/products`

Why pinned: Rust handler resolves-then-500s without a live INTX fetch (list_perps_products: coinbase/INTX markers, 27 lines).

Unpin plan:
1. Implement INTX products fetch in the Rust exchange stack (same path fee-summary took in 0.9.16/0.9.17: backend-rs/src/exchange.rs).
2. Pin success shaping with recorded-response unit tests on both sides (sandbox has no network).
3. Add parity scenarios (auth, keyless 503, per-account scoping, order-independence) mirroring test_exchange_client.py.
4. Roll out one batch at a time with live verification: diff product list vs Python on a live account, then remove the key from PYTHON_ROUTED + the nginx exact-entry pin (test_ledger.py enforces pin presence while listed).

### `GET /api/perps/portfolio`

Why pinned: Rust handler resolves-then-500s without live INTX balances (get_perps_portfolio: coinbase marker, 24 lines).

Unpin plan:
1. Same trajectory as products: INTX balances fetch in Rust exchange stack + recorded-response unit tests both sides.
2. Parity scenarios for auth/keyless/scope; then live-verify portfolio values vs Python on paper first, then a real account (read-only).
3. Remove key from PYTHON_ROUTED + nginx pin only after the live read matches.

### `POST /api/perps/positions/{position_id}/close`

Why pinned: Rust always-500s: success would be invented — Python resolves the broker from the position account (_client_for_position), prices via client.get_current_price, and settles through perps_executor.execute_perps_close (49-line handler).

Unpin plan:
1. Implement INTX close + confirmed-fill path in Rust (place order, confirm market fill, compute profit_usdc/pct exactly like the executor).
2. Recorded-response unit tests both sides for shaping; parity scenarios for 404/auth/keyless-500 paths.
3. LIVE-MUTATING: verify end-to-end on a paper perps position only — open + close via Rust, confirm fill + PnL math vs Python — then remove key from PYTHON_ROUTED + nginx pin.

### `POST /api/perps/positions/{position_id}/modify-tp-sl`

Why pinned: Rust commits only the DB half (bracket cancel/replace skipped — modify_tp_sl: coinbase marker, 96 lines); unpinning needs the exchange half.

Unpin plan:
1. Implement INTX bracket cancel/replace in the Rust exchange stack, keeping the DB write + exchange ops in the same order Python uses.
2. Recorded-response unit tests both sides; parity scenarios for validation/auth/DB-observable paths.
3. LIVE-MUTATING: verify bracket replace on a paper perps position (confirm resting orders actually move), then remove key from PYTHON_ROUTED + nginx pin.

### `GET /api/performance/capacity`

Why pinned: capacity reports the PYTHON web process's DB pool and host counters; the Rust port reports Rust's own 10-connection pool and host counters instead. Routing live traffic to Rust would silently retire Python pool visibility while Python is still the trading engine (today's incident class was exactly a Python pool exhaustion).

Unpin plan:
1. Retire the Python web process (Rust serves all live traffic).
2. Remove the key from PYTHON_ROUTED + the nginx exact-entry pin (test_ledger.py enforces pin presence while listed).

## Open doubts — resolved (see Doubt resolutions above)

The four doubts raised here (settings pair, reports/preview, performance trio stance, SPA denominator) are answered under Doubt resolutions; this section is kept as the original record.

## Recommended rollout order (dependencies first)

1. **Performance trio (i)** — pure in-process compute; port as Rust
   self-report endpoints (each reports its OWN process state). Parity
   asserts shape/keys + wall-clock sanity bounds, never values. Needs the
   ledger.py PYTHON_ONLY stance revisited (remove the three keys when
   ported with parity scenarios) — that stance change rides with the trio
   branch + full parity regen.
2. **Public-REST six (ii-c)** — a Rust public candle/ticker client already
   exists in the stream; add recorded-response unit tests both sides, then
   verify against live public Coinbase REST (sandbox proves only
   validation/auth shaping).
3. **Signed reads (ii-a) in HANDOFF-8 batches** — one batch at a time, each
   with read-only live verification via deployment/rust/live_parity.py
   (the fee-summary 0.9.16/0.9.17 trajectory). Until rolled out, the three
   budget fields stay carved out there.
4. **Signed writes (ii-b) on paper accounts only** — place/cancel, kill,
   rule-fire, paper-scoped webhook; confirm exchange-side effects +
   response shaping vs Python before any real-account rollout.
5. **Dashboard/status last** — explicitly blocked on the monitor-singleton
   / engine port (trading-engine phases 7-8); not schedulable until then.
6. **Perps pins (iii)** unpin per their plans as the signed/INTX client
   lands, one route at a time with live verification each.

## Doubt resolutions (recommendations, not open questions)

- **Settings pair stays together in (ii-d).** GET alone reads a singleton
  and looks portable, but splitting the pair invites drift while POST
  writes .env + live-mutates client creds. Port as a pair or not at all.
- **reports/preview stays in (ii-d).** Default path calls a live AI
  provider; an AI-off variant could move to (i) later with a no-AI parity
  scenario. Not now.
- **Performance trio moves to (i) with a ledger-stance change** (see order
  step 1). Parity asserts shape/keys, not values.
- **SPA catch-all: keep the row, mark it nginx.** Denominator becomes
  393 API + 1 nginx-served. Rule lives in parity/ledger.py `build()` (mark
  the `/{full_path:path}` row `served_by: "nginx"`, exclude it from the
  API denominator in `summary`), NOT hand-adjusted in the JSON.
  Implementation deferred to the trio branch: it changes `build()` output
  shape, which needs a full `pytest parity --write-ledger` regen, and no
  full parity run starts mid deploy-window while other suites are in
  flight.

## Ledger refresh 2026-11-01: all 96 Python-only routes

Source: `parity/route_ledger.json` `routes` (rust:false), `pinned` = `PYTHON_ROUTED`. Only the ledger
and the existing bucket sections were used. The 36 routes not yet in a bucket are NOT classified
here: their buckets are unverified and need a code grep for live-client markers, as in the Method
section above.

Coverage: 60 Python-only routes already have a bucket and one line each in the sections above
(ii-a 19, ii-b 6, ii-c 6, ii-d 24, iii 5 pinned including capacity; capacity is in iii, not i).
36 more are listed below. 60 + 36 = 96.

### Unbucketed: pinned in PYTHON_ROUTED, not in iii (28, bucket UNVERIFIED)

Pin reasons are not written down in this doc. Each pin needs a reason in `parity/ledger.py` before it is bucketed.

- `DELETE /api/transfers/{transfer_id}`
- `POST /api/transfers`
- `POST /api/accounts/{account_id}/sharing/invite`
- `POST /api/auth/signup`, `POST /api/auth/forgot-password`, `POST /api/auth/resend-verification`, `POST /api/auth/mfa/resend-email`
- `POST /api/bots/{bot_id}/start`, `.../stop`, `.../force-run`, `.../cancel-all-positions`, `.../sell-all-positions`
- `PUT /api/bots/rebalancer`
- `POST /api/positions/panic-sell`, `POST /api/positions/panic-sell-send-mfa`, `POST /api/positions/resize-all-budgets`
- `POST /api/positions/{position_id}/add-funds`, `.../cancel`, `.../cancel-limit-close`, `.../execution-mode`, `.../force-close`, `.../limit-close`, `.../resize-budget`, `.../update-limit-close`
- `POST /api/propguard/{account_id}/reset`
- `POST /api/reports/generate`
- `POST /api/sessions/terminate`, `POST /api/sessions/terminate-others`

Order-placing or order-cancelling names (panic-sell, force-close, sell-all-positions, cancel-all-positions, limit-close) fall under the Owner rule in `parity/ledger.py` (~line 283): a route that places, cancels or modifies a real order must stay Python-served unless certified. That is inferred from the names and the rule text, not checked per handler.

### Unbucketed: unpinned, not in any bucket above (8, bucket UNVERIFIED)

- `GET /api/accounts/{account_id}/blacklist-liquidation-settings`
- `PUT /api/accounts/{account_id}/blacklist-liquidation-settings`
- `GET /api/blacklist/collapse-risk`
- `GET /api/positions/blacklisted/by-account`
- `GET /api/positions/exit-progress/by-account`
- `GET /api/untradable-positions`
- `POST /api/bots/so-condition-preview`
- `PUT /api/positions/soft-block-config`

### Corrections to the bucket sections above

- `GET /api/performance/summary`, `POST /api/performance/client`, `GET /api/market-stream/health`, `GET /api/market-stream/warmup`, `GET /api/product-precision/{product_id}`: rust-served on this base. Remove from their buckets when the next ledger regen lands.
- `GET /api/performance/capacity` is python-only and pinned (see iii).

### Gaps this refresh did not verify

- Bucket for the 36 unbucketed routes above.
- Reasons for the 28 pins not in iii. Each needs a reason in `parity/ledger.py` before it is bucketed.
- Whether the ledger counts `WS /ws` and `GET /{full_path:path}` as API routes. The summary says 401 api_routes and 1 nginx_served, and this doc does not reconcile that with 402 rows.

## Bucket-36 classification (2026-11-01, base origin/main 0c2c16613)

Method: each handler found by its router decorator (grep, router prefix checked for the transfers router only).
Handler body and one callee level (functions it calls that are defined under backend/app) were grepped for
live-client markers: get_exchange_client_for_account, get_coinbase_for_account, CoinbaseClient, httpx/requests,
ws_manager, Valkey/redis, cancel_order, execute_buy/sell, send_email / send_mfa_verification_email, and similar. A route with no marker found is
an (i) candidate, not proof of purity. The marker list is a regex, not a type check, and two levels deep was not checked.
Pin reasons come from `parity/ledger.py` `PYTHON_ROUTED` comments and `UNWIRED_SIDE_EFFECTS` / `TRADING_PATH`.

### Pinned (28): classified below, none yet in iii, with live-marker class noted

No pinned route has an unpin plan in this doc yet. Each needs one before unpinning.

- Live-mutating (ii-b class; markers found; pin reason = TRADING_PATH owner rule, v3.60.0):
  - `POST /api/bots/{bot_id}/cancel-all-positions`: get_exchange_client_for_account (bot_control_router.py:144)
  - `POST /api/bots/{bot_id}/sell-all-positions`: execute_sell + get_exchange_client_for_account (bot_control_router.py:222)
  - `POST /api/bots/{bot_id}/stop`: cancel_order via deactivate_bot (bot_control_router.py:74)
  - `POST /api/positions/{position_id}/add-funds`: execute_buy + get_exchange_client_for_account (position_manual_ops_router.py:27)
  - `POST /api/positions/{position_id}/cancel`: get_exchange_client_for_account (position_actions_router.py:35)
  - `POST /api/positions/{position_id}/cancel-limit-close`: cancel_order (position_limit_orders_router.py:228)
  - `POST /api/positions/{position_id}/execution-mode`: cancel_order (position_limit_orders_router.py:269)
  - `POST /api/positions/{position_id}/force-close`: get_exchange_client_for_account + sell_slippage (position_actions_router.py:139)
  - `POST /api/positions/{position_id}/limit-close`: _exchange_for_position (get_coinbase / get_exchange_client_for_account) (position_limit_orders_router.py:72)
  - `POST /api/positions/{position_id}/update-limit-close`: _exchange_for_position (position_limit_orders_router.py:324)
- Pinned, no live marker at one callee level (bucket UNVERIFIED for live behavior; pin reason is owner rule):
  - `POST /api/bots/{bot_id}/start` (bot_control_router.py:32): no marker at one level.
  - `POST /api/bots/{bot_id}/force-run` (bot_control_router.py:106): no marker at one level.
  - `POST /api/positions/resize-all-budgets` (position_actions_router.py:458): no marker at one level.
  - `POST /api/positions/{position_id}/resize-budget` (position_actions_router.py:390): no marker at one level.
  - `POST /api/positions/panic-sell` (panic_sell_router.py:152): no marker at one level; the handler name suggests a sell, not traced further.
  - `PUT /api/bots/rebalancer` (bot_rebalancer_router.py:126): no marker at one level; ledger comment says config drives live trading.
- Pinned, email side effect (UNWIRED_SIDE_EFFECTS, reason recorded in ledger.py): send_email or send_verification/invitation email helpers, no exchange marker:
  - `POST /api/accounts/{account_id}/sharing/invite` (account_sharing_router.py:53)
  - `POST /api/auth/signup` (auth_core_router.py:528)
  - `POST /api/auth/forgot-password` (password_router.py:36)
  - `POST /api/auth/resend-verification` (email_verify_router.py:98)
  - `POST /api/auth/mfa/resend-email` (mfa_email_router.py:260)
  - `POST /api/reports/generate` (reports_generation_router.py:577): Rust only inserts the pending row; Python runs generation.
- Pinned, panic-sell MFA step (v3.60.0 comment): `POST /api/positions/panic-sell-send-mfa` (panic_sell_router.py:93), send_mfa_verification_email; the ledger says it is a panic-sell flow step.
- Pinned, v3.60.0 comment, no marker found at one level:
  - `POST /api/propguard/{account_id}/reset` (prop_guard_router.py:122): re-arms a killed account.
  - `POST /api/sessions/terminate` (sessions_router.py:97)
  - `POST /api/sessions/terminate-others` (sessions_router.py:133)
- Pinned, transfers (v3.60.0 comment says transfers move money):
  - `POST /api/transfers` and `DELETE /api/transfers/{transfer_id}` (transfers_router.py:145 and :180, prefix `/api/transfers`): no live-client marker in transfers_router.py. Not traced into the transfer code. UNVERIFIED.
- Pin reason: none recorded on any of the 28 beyond the comments above. The ledger's `pinned` flag is `PYTHON_ROUTED`, and each entry is covered by a comment or rule.

### Unpinned (8)

- (i) candidate, no live marker at one callee level (UNVERIFIED depth):
  - `GET /api/blacklist/collapse-risk` (blacklist_router.py:121)
  - `GET /api/positions/blacklisted/by-account` (position_blacklisted_router.py:37): mentions liquidation_eligible; no marker at one level.
  - `GET /api/positions/exit-progress/by-account` (position_exit_progress_router.py:25)
  - `POST /api/bots/so-condition-preview` (bot_validation_router.py:256)
  - `PUT /api/positions/soft-block-config` (position_query_router.py:822): writes config that gates trading. Read-only status is not the same as harmless; re-check the gate before treating it as (i).
  - `GET /api/untradable-positions` (untradable_positions_router.py:37): 136-line handler, no marker at one level. Not fully read. UNVERIFIED.
- Settings pair, no marker at one level, but the pair rule from the Doubt resolutions section applies. The GET and PUT must be bucketed together:
  - `GET /api/accounts/{account_id}/blacklist-liquidation-settings` (blacklist_liquidation_router.py:28)
  - `PUT /api/accounts/{account_id}/blacklist-liquidation-settings` (blacklist_liquidation_router.py:44): PUT alters liquidation behavior, which may place orders. Not traced beyond one level.

### Gaps

- Two-level callee traces were not done. The (i) candidates above are not proof of purity.
- Liquidation and blacklist-driven exit behavior were not traced to the order-placing services.
- The `transfers_router.py` handlers were located by decorator; their bodies were not read.

## Two-level trace of the 14 UNVERIFIED routes (2026-11-02, base origin/main 219729cd3)

Method: from each handler, callees were followed to depth 4 under backend/app (handler, then 3 more levels) using a name regex
for live-client markers: get_exchange_client_for_account, get_coinbase_for_account, CoinbaseClient, httpx/requests, ws_manager,
Valkey/redis, place_order, cancel_order, execute_buy/sell, get_current_price, sell_slippage, PublicMarketDataClient, send_email.
Limits: names defined outside backend/app are not followed. Background tasks are followed only where the task function is
called by name in the same chain. A route with no marker found within depth 4 is an (i)/(ii-d) candidate, not proof of purity.

### Reclassified

- **`POST /api/positions/panic-sell` (panic_sell_router.py:152): moves from UNVERIFIED to ii-b, LIVE-MUTATING, pinned, not in iii.**
  The handler only starts `_run_panic_sell` (background task). That task runs `_execute_panic_sell` -> `_phase_close_positions`
  -> `_close_positions_by_sell`, which calls `get_exchange_client_for_account`, `cancel_pending_orders_on_exchange`, and
  `exchange.get_current_price` before market-selling. Verified by reading the file, not by the automated walk, which did not follow
  the background-task launch. Pin reason: TRADING_PATH owner rule.
- **`POST /api/bots/{bot_id}/start` and `.../force-run`: ii-d (engine counterpart), pinned, not in iii.** No live-client marker within depth 4.
  `force_run_bot` only sets a flag for the next monitor cycle (bot_control_router.py:127, "Will execute on next monitor cycle").
  Live trading happens in the monitor, so these need the monitor counterpart before any unpin. Pin reason: TRADING_PATH owner rule.
- **`POST /api/positions/resize-all-budgets` and `.../resize-budget`: (i)-candidate with no marker within depth 4, pinned, not in iii.** Pin reason: TRADING_PATH owner rule. Whether the budget change affects live sizing was not traced beyond the handler's callees.
- **`PUT /api/bots/rebalancer`: ii-d, pinned, not in iii.** No marker within depth 4, but the ledger comment says the config drives live trading. That is stateful config, so it needs the engine counterpart before unpin.
- **`POST /api/bots/so-condition-preview`, `PUT /api/positions/soft-block-config`, `GET /api/untradable-positions`, `GET /api/blacklist/collapse-risk`, `GET /api/positions/blacklisted/by-account`, `GET /api/positions/exit-progress/by-account`:** no marker within depth 4. Stay (i)-candidates. soft-block-config still gates trading as a config write.
- **`GET`/`PUT /api/accounts/{account_id}/blacklist-liquidation-settings`:** no marker within depth 4. The pair stays together under the settings rule (ii-d precedent). The PUT may affect liquidation behavior, which was not traced beyond depth 4.

### Transfers bodies (read, not walked)

- **`POST /api/transfers`** (transfers_router.py:145): verifies the account belongs to the user, then inserts an `AccountTransfer` row (source="manual") and commits. No exchange or external call in the body.
- **`DELETE /api/transfers/{transfer_id}`** (transfers_router.py:180): selects the user's transfer, then deletes the row and commits. No exchange or external call in the body.
- Both are DB-only record writes. Their pin reason is the v3.60.0 comment that transfers move money. The record writes do not move money themselves.

### Gaps

- The depth-4 walk does not follow names defined outside backend/app, and it does not follow background-task launches except by name in the same chain (panic-sell was found by reading the file).
- Liquidation behavior behind the blacklist settings PUT and the resize-budget path were not fully traced.

## Refresh 2026-11-21: `retires_with: "python-trader"`

Some Python-only routes control or read in-process Python TRADER singletons
(MultiBotMonitor, shutdown_manager, _trading_pair_monitor) and can never be
ported at the web layer; they retire with the Python trader. They stay
Python-served and tracked but leave the "routes to port" denominator. The set is
`RETIRES_WITH_TRADER` in `parity/ledger.py` (9 routes: `POST /api/monitor/start|stop`,
`POST /api/system/prepare-shutdown|cancel-shutdown`, `GET /api/system/shutdown-status`,
`GET /api/system/pair-monitor/status`, `POST /api/system/pair-monitor/sync`,
`GET /api/dashboard`, `GET /api/status`); each row carries `retires_with`.
Summary: 402 routes / 309 rust / 93 Python-only = 83 `portable_remaining` +
9 `retires_with_python_trader` + 1 nginx-served SPA catch-all. Existing counts are unchanged.
Not included: bot start/stop/force-run (DB flag writes, portable once certified) and
`GET /api/performance/capacity` (Python web process pool, retires with the web process, not the trader).
