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

## Explicitly NOT building (trigger in brackets)

- k8s [deploy/team pain] · service splits [measured scaling need] ·
  DB sharding [tens of millions rows] · multi-region [paying cross-region
  users] · Valkey Cluster/Sentinel [memory > box or HA SLA] ·
  sharded trader [cycle time > min interval] · managing others' live money,
  copy-trading, performance fees [lawyer clearance first — registration cliff].
