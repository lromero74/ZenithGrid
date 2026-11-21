# Audit Readiness Groundwork

> Research brief, 2026-10-01. NOT legal advice — technical groundwork for a later attorney conversation.

Evidence from shared checkout @ `main`, read-only. Key files: [backend/app/encryption.py](backend/app/encryption.py), [backend/app/models/trading.py](backend/app/models/trading.py), [backend/app/auth/dependencies.py](backend/app/auth/dependencies.py), [backend/app/trading_engine/order_logger.py](backend/app/trading_engine/order_logger.py), [backend/app/cleanup_jobs.py](backend/app/cleanup_jobs.py), [MULTI_USER_AUDIT_PLAN.md](MULTI_USER_AUDIT_PLAN.md), `deployment/` (`deploy.sh`, `ship-lightsail.sh`).

## 1. Tier → regime table (one line WHY each)

| Tier | Regime | Why it plausibly triggers |
|---|---|---|
| (a) Self only | Exchange API ToS (Coinbase) | API use bound by ToS; key-scope abuse / rate abuse = ban, loss of own trading |
| (a) Self only | Tax recordkeeping (IRS) | Real-money trading = taxable events; needs complete trade records |
| (b) Friends/family accounts | SEC investment-adviser (or state RIA) | Managing others' accounts for compensation (even soft/expected) = advice business; family-office exclusion is narrow — friends don't qualify |
| (b) Friends/family accounts | SEC/state custody rule | Holding others' API keys with trading authority ≈ custody; triggers surprise-exam/audit expectations |
| (b) Friends/family accounts | CFTC/NFA CTA (if perps) | `perps_executor.py` exists — trading margined/leveraged products for others = CTA registration risk |
| (b) Friends/family accounts | FinCEN MSB / state money-transmitter | Likely NOT triggered if you only hold API keys on users' own exchange accounts (no funds flow through you) — but needs lawyer confirmation; pooled routing WOULD trigger |
| (b) Friends/family accounts | CCPA/CPRA (+GDPR if EU users) | Storing others' PII/credentials = privacy deletion/access duties |
| (c) Outside investor pool | All of (b) plus: SEC fund adviser (Form ADV, Reg D), independent audit | Pooled capital = fund; investors will demand audited financials + custody controls |
| (c) Outside investor pool | CFTC CPO + NFA membership (if perps/commodity interests in pool) | Operating a pool trading commodity interests = CPO |
| (c) Outside investor pool | AML/KYC (BSA) + accredited-investor verification | Taking outside money = identity verification + suitability duties |
| (c) Outside investor pool | SOC 2 (investor-demanded) | No statute requires it, but outside capital effectively requires it |
| (d) SaaS signals, no customer funds | SEC adviser (publisher's exclusion test) | Generic impersonal signals may be excluded; tailored/per-user bots likely = advice — lawyer call |
| (d) SaaS signals, no customer funds | SOC 2 + CCPA/GDPR + ToS/disclaimers | Enterprise buyers require SOC 2; subscriber PII = privacy duties; no MSB/custody (never touches funds) |
| All | PCI-DSS — NEVER applies | No card data anywhere; no payment processing in codebase |
| All | HIPAA — NEVER applies | No health data |

## 2. Regime → concrete controls (exists vs gap)

- **Audit logging (immutable trade + access trail).** HELPS: `trading_engine/order_logger.py` writes `OrderHistory` + `AIBotLog` (full decision trail); `Perm` enum + `require_permission()` gates in `auth/dependencies.py`; RBAC enforced on account mutations (`accounts_mutation_router.py`). GAPS: no evidence log is append-only/immutable (no immutability constraint found); **`cleanup_jobs.py` affirmatively DELETES old decision logs, closed positions, failed orders per configurable retention — directly conflicts with a 3–7yr financial-audit trail.** No admin-action audit log (who changed keys, roles, deployments) found. Events needed: order lifecycle, key create/rotate/delete, role grants, config/strategy changes, login/auth failures, data exports/deletions — timestamped, actor-attributed, non-deletable.
- **API key custody.** HELPS: Fernet encryption at rest (`encryption.py`, incl. MultiFernet rotation support), keys masked in API responses (`mask_api_key`), per-account rows with `user_id` owner + `is_paper_trading` flag (`models/trading.py`). GAPS: single shared `ENCRYPTION_KEY` in `.env` for all tenants (no per-tenant KMS/envelope encryption); no key-scope validation at onboarding (nothing found enforcing withdraw-disabled / trade-only Coinbase scopes); rotation supported by library but no rotation workflow/schedule.
- **Change control / separation of duties.** GAP: single-operator deploys (`deployment/deploy.sh`, `zgctl.py`; the Lightsail `ship-lightsail.sh` is dormant since 2026-11-21) + in-app restart/shutdown endpoints (`routers/system_router.py`) = one person can ship + restart prod. Fine for (a); fails any fund/SOC 2 audit. No signed releases / deploy approvals.
- **Data retention/deletion.** HELPS: configurable retention cleanup exists. GAP: retention is one knob deleting mixed record types — regulated trade records and deletable PII need separate policies; no GDPR/CCPA export-or-delete tooling found (grep for gdpr/ccpa/right-to-delete: no hits).
- **Incident response evidence.** GAP: no runbook/evidence-pack (which logs to freeze, how to prove scope of a key leak). Structured logs exist (`backend/logs/`, `log_config.json`) but no tamper-evident store.

## 3. Likelihood × consequence rank + phased checklist

Rank for Louis's path (live Coinbase now, outside money possible): **(1) Exchange ToS/key-scope hygiene, (2) SEC adviser question the moment a second person's money is involved, (3) custody/CTA tripwires, (4) SOC 2/privacy at SaaS-or-investors stage.**

**Build NOW (cheap, useful regardless):**
- Enforce + verify `is_paper_trading` separation (paper creds can never reach live endpoints) — flag exists in `models/trading.py`, enforcement unverified.
- Validate exchange key scopes at onboarding (reject withdraw-enabled keys).
- Exclude financial records (`OrderHistory`, fills) from `cleanup_jobs.py` deletion; split retention: trading records = retain 7yr, ephemeral logs = short.
- Add append-only admin/key-management audit log (actor, action, timestamp; no delete path).
- Document key-compromise rotation runbook (MultiFernet already supports it).

**Before outside money (any of tiers b/c):** per-tenant encryption (KMS/envelope), independent audit + custody arrangement, CTA/CPO + MSB/money-transmitter lawyer clearance, two-person deploy rule, SOC 2 Type I start, CCPA/GDPR export/delete endpoints, accredited-investor/KYC flow.

**LATER (at scale):** SOC 2 Type II, full BSA/AML program, ERISA check if pension capital.

## 4. Architecture blockers

1. **Commingled funds / shared exchange account across tenants = BLOCKER** for (b)/(c) — triggers fund + custody + CPO analysis. Required: strictly segregated per-user exchange accounts, each user's own API keys.
2. **Legacy unscoped rows** — `user_id` nullable "for migration" on several `models/trading.py` tables: pre-scoping rows can leak across tenants; backfill + NOT NULL before onboarding anyone.
3. **Incomplete tenant isolation** — `MULTI_USER_AUDIT_PLAN.md` phases (background services, cache scoping, per-user exchange clients) still in flight: cross-tenant signal/order bleed risk until done.
4. **Paper/live confusion** — single accounts table with a boolean flag; any missed `is_paper_trading` check routes real money. Needs a query-layer guarantee, not per-call discipline.
5. **Single-operator deploy + destructive retention** (above) silently void auditability; must fix before any investor/enterprise diligence.

## Open questions for a lawyer

1. Does trading via API keys on friends' own Coinbase accounts (no fund movement through Louis) constitute investment advice / custody / money transmission, and at what headcount/compensation?
2. Does the existing perps path (`perps_executor.py`) create CTA/CPO exposure, and does Louis's own perps trading change anything?
3. Publisher's exclusion viability for a future signals-SaaS tier vs per-user bot customization.
4. Required record-retention period and acceptable storage for each tier; accredited-investor/KYC obligations if outside capital materializes.