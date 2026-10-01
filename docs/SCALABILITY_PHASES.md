# Scalability Phases (maintained)

> The phased code/architecture work list for keeping ZenithGrid ready for
> single-tenant production today and multi-tenant scale later. Updated as
> phases complete. Background: `docs/MULTI_TENANT_READINESS_PLAN.md`
> (architecture), `docs/AUDIT_READINESS.md` (audit controls),
> `docs/LEGAL_REQUIREMENTS_CHECKLIST.md` (legal surface — not legal advice).
> Full-Rust migration status: `parity/route_ledger.json`.

## Phase 0 — single-tenant production (now, always)

- Full-Rust strangler to 394/394 genuinely served (no stubs, no permanent
  pins); pins come out route by route with live verification.
- Zero failures AND zero warnings on every gate; guard test for every fix.
- Nightly DB backups + WAL proven; restore drill before any host move.
- Valkey capped (1gb volatile-lru, done 2026-10-01); page on sustained
  `evicted_keys > 0`.

## Phase 1 — tenancy hygiene (do now; cheap, useful regardless)

- [ ] Per-router cross-user/cross-account isolation tests (account HARD RULE
  proven per surface, not just portfolio).
- [ ] Paper/live choke point: one query-layer guarantee for
  `is_paper_trading` (today: per-call discipline) + verify paper creds can
  never reach live endpoints.
- [ ] Exchange key-scope validation at onboarding (reject withdraw-enabled
  keys) + rotation runbook (MultiFernet already supports it).
- [ ] Append-only admin/key-management audit log (actor, action, timestamp,
  no delete path); exclude financial records (`OrderHistory`, fills) from
  `cleanup_jobs.py` deletion (retain 7yr trading records, short ephemeral).
- [ ] Redis-port the user/IP rate limiters (small; unblocks 2nd web replica).
- [ ] Backup-restore drill; document which APScheduler jobs must run once.
- [ ] Risk disclaimer fires immediately before connecting a *live* key
  (today: signup/dashboard); AI-opinion cards labeled "not advice" inline.

## Phase 2 — first tenants (~10 accounts; triggers: monitor cycle time near
check intervals, or 2nd paying user)

- [ ] 2nd web replica + Redis fan-out verified across replicas.
- [ ] Postgres read replica (`read_database_url` exists — one-line swap).
- [ ] Scheduler single-owner locks (per-job distributed lock via existing
  lease primitive).
- [ ] Per-tenant trading quotas / REST-budget fairness (one tenant must not
  eat the 48/min global budget); per-tenant AI-spend caps.
- [ ] Shard trading-leader lease (`zenith:trading-leader:{shard}`), partition
  bots by tenant.
- [ ] Terms versioning (`terms_accepted_at` → store version accepted);
  standalone ToS + Privacy Policy pages; breach playbook drafted.

## Phase 3 — scale + outside money (triggers: outside capital, 100+ tenants,
or p95/order-volume breach)

- [ ] Per-tenant KMS/envelope encryption (design in Phase 1, build here);
  strict per-user exchange accounts/keys, backfill nullable `user_id` rows
  to NOT NULL first.
- [ ] Partition `trades`/`order_history`/telemetry (tens of millions rows or
  p95 breach); managed Valkey/ElastiCache when memory or HA SLA demands.
- [ ] SOC 2 Type I start; accredited-investor/KYC flow; CTA/CPO + MSB
  lawyer clearance before any pooled/margined product for others.
- [ ] Tamper-evident record store; tax-report export with disclaimer.

## Zero-downtime patching (phased)

Context: patches today restart services; a trader restart resets quote
warmup (MODULAR_SERVICES.md: stream lives in the trader until stage B).
Per-service units + `zgctl` (v3.57.0, `deployment/services.toml`) already
limit blast radius. Method, cheapest first:

- [ ] Phase A — minimal restarts (built; keep enforcing). Router-only
  releases restart only web; frontend activates via atomic symlink swap
  (`activate-frontend-release.sh`, no restart); trader restarts drain via
  SIGTERM → `shutdown_manager.prepare_shutdown(60s)` → lease release, with
  `TimeoutStopSec=90` on the unit and `/api/health` (status + process_role)
  readiness gates between steps. Trader-code releases still cost warmup.
- [ ] Phase B — lease-aware trader handoff (build). Today `acquire()` raises
  when the lease is held and `Restart=always` crash-retries until free; add a
  wait-for-lease acquire mode with timeout and a `zgctl` stop-drain-then-start
  sequence (old drains in-flight orders, releases `zenith:trading-leader`,
  new acquires). Overlap-then-handoff does NOT work with current semantics.
- [ ] Phase C — cheap trader restarts (build; the real enabler). Persist what
  a new trader needs to resume near-full instead of rebuilding: closed-candle
  history windows per (product, timeframe) incl. the ONE_DAY ATR lookback
  (DB-backed `candle_history_store` + 24h-Valkey checkpoints exist, but
  restarts still pay gap-repair + route-ownership re-establishment), warm
  flags/stream health, route ownership; exchange-client cache rebuilds freely.
  Structural fix is MODULAR_SERVICES stage B (stream as its own service: only
  stream releases cost warmup). Scheduler single-owner locks (Phase 2 item)
  are prerequisite so a restarted trader cannot double-run jobs.
- [ ] Phase D — expand-contract migrations (new discipline). Today: stop all
  consumers, migrate alone, `zgctl` refuses migration releases
  (docs/DEPLOYMENT.md). Zero-downtime schema changes need additive-migrate →
  backfill → contract-removal conventions plus a CI check.
- [ ] Phase E — multi-host (later). 2nd host warm standby + DNS/tunnel
  cutover; true rolling web restarts need a 2nd web replica behind an nginx
  upstream pool (Phase 2 item) — today web restarts are brief API gaps, not
  zero-downtime.

What NOT to do: never two live traders (lease is fail-closed,
`os._exit(70)` on loss); never restart the trader for web-only changes
(enforced by the import-graph test); never migrate against running processes
until Phase D lands; never overlap old/new trader and assume handoff.

## Explicitly NOT building (trigger in brackets)

- k8s [deploy/team pain] · service splits [measured scaling need] ·
  DB sharding [tens of millions rows] · multi-region [paying cross-region
  users] · Valkey Cluster/Sentinel [memory > box or HA SLA] ·
  sharded trader [cycle time > min interval] · managing others' live money,
  copy-trading, performance fees [lawyer clearance first — registration cliff].
