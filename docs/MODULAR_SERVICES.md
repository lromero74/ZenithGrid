# Modular services and targeted restarts

Status: **stage A deployed; stage B in progress** (updated 2026-10-23).
Fedora (production since 2026-11-21) uses separate PostgreSQL, Valkey, Python web, and Python trader user
units under `zenithgrid.target`. A checked-in service graph and `zgctl` drive
minimal restarts. Rust web and shadow stream run as separate services. The
remaining warmup limitation is that quote warmup still belongs to the Python
trader, so a trader restart resets it. For host-specific unit layouts and the
promotion/failback sequence, see the [production host switch
checklist](PRODUCTION_HOST_SWITCH.md).

## Where we are (2026-10-23)

**Quote warmup still resets on trader restart.** Fedora's Python services are
separate units (`zenithgrid-postgres`, `zenithgrid-redis`, `zenithgrid-web`,
and `zenithgrid-trader`) grouped under `zenithgrid.target`. A web-only or
Rust-only release can leave the trader and its warmup running. The current
Rust web release serves 306 of the 399 `/api/` routes through the parity-built
nginx map; the Python web process serves the rest and remains the fallback.
The Rust market stream is still in shadow mode; the Python trader remains the
live trading engine.

- Warmup is now **visible**: v3.56.0/v3.56.1 publish per-series warmup
  progress (ready/warming/awaiting-repair series, candles held vs needed,
  trend-based completion estimate) and show it to superusers on the Admin
  page (`GET /api/market-stream/warmup`).
- The Rust web backend (`zenithgrid-rs`) and the Rust shadow stream
  (`zenithgrid-stream-rs`) already run as **separate units** with targeted
  restarts (`deployment/rust/activate-rust-release.sh`): a Rust release never
  touches the Python stack.

## Staged delivery

| Stage | What changes | What it buys |
|---|---|---|
| **A. Split units + graph orchestrator** (built v3.57.0; prod cutover via `zgctl adopt`) | `zenithgrid-local` becomes per-service units (postgres, valkey, web, trader; rust-web and rust-stream join the same graph), each with orphan-safe stop logic. A checked-in service graph (`deployment/services.toml`: units, `after` dependencies, owned paths, readiness gates) drives a CLI that computes and runs minimal restarts. | Web-only, frontend-only, Rust and config releases **stop restarting the trader**, so warmup survives them. Trader-code releases still restart the trader and its warmup. |
| **B. Warmup leaves the trader** (decision D cutover) | The market stream runs as its own service (the Rust stream, after its REST canonicalization/repair port and parity bar are met; see `docs/RUST_MIGRATION_PLAN.md`), writing the candle histories the trader reads from Valkey. | Trader restarts find quotes **already warm**; only a stream release (or its dependencies) costs warmup. |

### The CLI (`deployment/zgctl`, stage A)

One tool, read-only unless asked to act:

- `zgctl graph` draws the service dependency graph (text tree; `--dot` for
  Graphviz) with each unit's live state, version and readiness.
- `zgctl plan <from-tag> <to-tag>` maps the changed paths to services through
  the graph (unmapped paths mean **every Python service**, so a missing rule is
  never silent), adds everything that depends on them, and prints the minimal
  restart set in dependency order: which steps run in sequence, which in
  parallel, and what keeps running (including whether warmup survives).
- `zgctl restart <services…>` / `zgctl deploy <tag>` performs a plan: stop
  dependents first, restart in order, wait on each readiness gate, run the
  distrobox orphan check after every step, stop and report on the first
  failed gate. `--dry-run` everywhere; `--all` for a full ordered restart.
- Migrations are a plan step: dump, stop the schema consumers, migrate
  against the database alone, then restart them.

The graph file is tested (every path owned or covered by the default, no
cycles, every unit has a readiness gate), and the planner is pure and
unit-tested on real tag diffs; only the executor talks to systemd.

As built (v3.57.0): `deployment/services.toml`, `deployment/zgctl.py`, units
and run scripts in `deployment/fedora/` (operations: docs/DEPLOYMENT.md,
"Per-service units and targeted restarts"). Replayed on real releases, the
planner shows what the old one-unit layout cost: v3.55.3 (the News
"Find Reading" fix) needed no restart at all, and a router-only release
restarts only web. Two defects surfaced while making "routers are web-only"
true: a scheduled job imported a router (moved to
`services/friend_request_limiter.py`, now self-pruning), and the in-memory
cleanup job ran only in the trader, so web-process state (stale WebSocket
connections, chat/game limiters, game rooms, public rate limiter, intrusion
detector) was never pruned in the split deployment (it now runs in both
roles).

## Problem

On fedora.local one user unit, `zenithgrid-local.service`, runs
`deployment/run-zenithgrid-local.sh`, which starts PostgreSQL 16, Valkey, the
web Uvicorn and the trader Uvicorn together. The market stream (Coinbase
WebSocket ingestion, candle building, gap repair, REST backfill, checkpoints)
lives inside the **trader** process. So:

- Any release, even a copy change in a web route, restarts the database, the
  cache, the trader, and the stream.
- A stream restart costs warmup: candle histories reload from Valkey
  checkpoints (24h TTL), but every minute the process was down becomes a live
  gap to repair, route ownership is re-established, and bots cannot evaluate
  until histories are contiguous again.
- The stream shares one event loop with trading. The 2026-09-25 incident
  (v3.54.4) showed the cost: a backlog re-scan pinned that loop at 100% CPU,
  which starved WebSocket keepalives (reconnect storms, 256/500 stale
  products), REST warmup (~6 canonical requests/min of 285 allowed), and route
  lease renewals (2,298 losses). The trader then never finished warming.

## Target topology

Each box is its own service with its own restart lifecycle. Arrows are
start-order dependencies; data flows through Postgres and Valkey.

```
postgres ─┐
          ├─> stream (quote warmer) ──> Valkey: candles, health, "warm" flags
valkey  ──┘        │
                   ├─> trader   (engine: evaluates on warm candles, places orders)
                   └─> web      (API; Rust v4 web alongside during migration)
```

| Service | Unit (fedora user unit) | Restart when | Readiness gate |
|---|---|---|---|
| PostgreSQL 16 | `zenithgrid-postgres` | PG version/config change, migrations that require it | `pg_isready` on :5433 |
| Valkey | `zenithgrid-valkey` | Valkey version/config change | `PING` |
| Market stream (quote warmer) | `zenithgrid-stream` | `market_stream/`, candle/coinbase public API code, stream config | publishes `zenith:market-stream:health`; readiness key `zenith:market-stream:ready` when histories needed by active routes are contiguous |
| Trader | `zenithgrid-trader` | trading engine, strategies, exchange clients, monitors, models | `/api/health` role=trader + trading-leader lease held |
| Web (Python) | `zenithgrid-web` | routers, services used only by the API | `/api/health` role=web |
| Web (Rust v4) | `zenithgrid-rs` | `backend-rs/` | `/api/health` via `:8200` + live parity smoke |

The stream service is the **only** writer of candle histories and stream
health. The trader reads warm histories from Valkey (it already persists and
reloads them through `checkpoint.py`), so a trader restart finds quotes
already warm, and a stream restart does not interrupt the trader's open
position management (which keeps its REST fallback).

## Restart orchestration

`deployment/release.py` (to build) replaces "restart everything":

1. Compute the change set: `git diff --name-only <deployed-tag> <new-tag>`.
2. Map paths to services with a checked-in table
   (`deployment/service_map.toml`): e.g. `backend/app/market_stream/**` ->
   stream; `backend/app/routers/**` -> web; `backend/app/models/**`,
   `backend/migrations/**` -> web + trader + stream (schema consumers);
   `backend/requirements.txt` -> every Python service; `backend-rs/**` ->
   zenithgrid-rs. Unmapped paths default to **all Python services**, so a
   missing rule is never silent.
3. Plan in dependency order and print it (`--dry-run` shows it and changes
   nothing):
   - sequential: postgres -> valkey (only if affected) -> migrations (when
     `backend/migrations` changed: dump, run against the DB only) -> stream;
   - then in parallel: trader || web || zenithgrid-rs.
4. Restart each affected service, wait for its readiness gate, then run the
   distrobox orphan check before the next step. Anything unaffected keeps
   running.
5. `--all` forces a full restart in the same order (reboots, dependency
   bumps, when in doubt).

Guards: never run two traders (the Valkey trading-leader lease still fences);
never migrate against running consumers (the plan stops the schema consumers
first); on any failed readiness gate, stop and report, leaving earlier
services up.

## Measured after the fixes (2026-09-25)

v3.54.4 (O(1) capture accounting) and v3.54.5 (bisect window lookups)
removed the two CPU amplifiers. On a fresh v3.54.5 trader: loop CPU mostly
~25% (occasional transient spikes that drain), 0 reconnects, 1,990/1,990
routes held with 0 lease losses, and evaluations clear (bot 39: 51 of 249
pairs evaluated per candle ~40 min in, 69 still warming). Warmup is still
slower than DEPLOYMENT.md's "~20–30 min": REST usage is ~90/min of 300,
with repair spending ~70/min against a 284/min allowance, so repair
throughput is bound by per-iteration processing in the shared Python
process, not by the Coinbase budget. That is the case for moving the stream
into its own (Rust) service rather than tuning the Python loop further.

## Delivery plan

1. **Split the fedora unit (v3, small).** Replace `zenithgrid-local` with
   postgres/valkey/web/trader units (the dormant Lightsail topology already split
   web and trader). No code change; restarts of web stop touching trader, DB,
   and cache. Keep `zenithgrid-local` as an alias target that starts all.
   History to respect: fedora *had* per-process units
   (`zenithgrid-postgres/-redis/-web/-trader`) and they were masked in favor
   of the unified stack on 2026-08-07 (f49adb26, no reason recorded). The
   likely cause is the distrobox orphan problem: `systemctl stop` kills only
   the `distrobox enter` wrapper, leaving the real process (and its port or
   trading-leader lease) alive in the container. `zenithgrid-local` solves
   that with explicit `ExecStop`/`ExecStopPost` pkill of the exact uvicorn
   command lines; every split unit must carry the same pattern for its own
   process, and the orchestrator runs the orphan check after each restart.
2. **Orchestrator (v3).** `deployment/release.py` + `service_map.toml` with
   tests for the path mapping, dependency ordering, and the "unmapped means
   everything" rule. `/shipit` and DEPLOYMENT.md switch to it.
3. **Stream as its own service.** Two routes, to decide (see below):
   - v3: run the existing Python market stream in its own process
     (`PROCESS_ROLE=stream`), trader consumes via Valkey. Moderate refactor:
     today the stream calls into trader-side evaluation and route ownership
     in-process.
   - v4: build the stream service in Rust first (plan phase 6 pulled
     forward, as decision 5 anticipated). It is the hottest CPU path in the
     system (the profile that found the v3.54.4 bug), and a separate Rust
     process removes the shared-event-loop failure mode entirely.
4. **Readiness contract.** Stream publishes per-route warm status; trader and
   web read it instead of inferring warmth from their own in-memory state.

## Decision (Louis, 2026-09-25): D — the stream is built directly in Rust

Stream extraction in Python first (sooner, then ported later) or directly as
the first large Rust service (one implementation, bigger first step)?
Chosen: **Rust directly**, no interim REST handback. Rollout: a shadow Rust
service writes its own Valkey namespace (`zenith:market-stream-rs:*`) and a
comparator measures agreement with Python's histories; then Python gains an
"external stream source" mode (paper first); then cutover. The trader
publishes the series it keeps warm at `zenith:market-stream:requirements`
(v3.55.0) so the Rust service needs no strategy code to know what to warm.
The original recommendation was to land steps 1–2 first. Steps 1–2 already
remove most restart churn (web-only releases stop restarting the stream), and
v3.54.4 removed the CPU amplifier that made warmup fail.
