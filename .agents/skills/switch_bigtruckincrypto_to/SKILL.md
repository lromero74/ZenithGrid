---
name: switch_bigtruckincrypto_to
description: Move ZenithGrid production between lightsail, fedora.local, and ec2 with costed plan and explicit permission.
---

# Switch BigTruckInCrypto Production Host

Migrate live ZenithGrid production (`bigtruckincrypto.com`,
`bigtruckincryptobot.com`, `@`+`www` on each) to the target named as the
skill argument: `lightsail`, `fedora.local`, or `ec2`. Read
`docs/DEPLOYMENT.md` (topology, per-host delta table, failback runbook) and
`docs/DB_BACKUPS.md` (S3 relay, timer, WAL) first — they are authoritative;
this skill adds the decision flow, not a second runbook. Use
`docs/PRODUCTION_HOST_SWITCH.md` as the canonical end-to-end checklist for
both promotion and failback; keep it current when a cutover reveals a missing
prerequisite. The deployment and backup docs remain the host-specific
reference.

## Hard invariants (never violate)

- Never run traders on two hosts at once. Each host has its own Redis, so the
  trading-leader lease does NOT protect across hosts.
- Migration order: stop source web+trader → `pg_dump -Fc` → relay → restore
  on target → verify counts → start target → verify both health endpoints and
  fresh stream telemetry → flip the four Cloudflare DNS records → confirm
  public traffic → safe-state the source.
- Bulk data moves host-to-host via the `s3://REDACTED-BACKUP-BUCKET` relay
  (push from source, pull on target). Never relay multi-GB dumps through the
  operator laptop (often cellular).
- Snapshots are taken AFTER trading stops, with app units disabled, so a
  restore can never boot into a live trader (no split-brain on failback).
- Read-only until permission: recon (versions, unit states, DNS, snapshot
  inventory, backup timer) is free; anything that stops, writes, deletes, or
  flips DNS needs explicit approval (see Permission gate).

## Flow

1. Resolve the target from the argument. `ec2` has no provisioned host yet:
   treat it as plan-only (instance type, EBS, static IP, provisioning steps,
   then the standard migration) and say so.
2. Recon read-only: source/target unit states, `git describe` on both
   checkouts vs the deployed tag, current DNS values, Lightsail
   instance/snapshot inventory, backup timer state.
3. Ask the operator (structured questions, then wait):
   - confirm source → target and accept a trading pause during dump/restore;
   - snapshot retention (keep which snapshots; snapshots cost $0.05/GB-mo);
   - source end-state: stopped instance vs delete (Lightsail), or
     disabled units (fedora);
   - DNS cutover timing (immediately after verify, or hold).
4. Present the cost estimate (below) and the step-by-step plan.
5. Permission gate: execute ONLY after the operator explicitly approves the
   plan. Report each phase (stopped, dumped, restored + row counts, healthy,
   DNS flipped, source safe-stated) with verification output.

## Cost estimates (verify against AWS before quoting)

- `lightsail` large_3_0 (2 vCPU / 8 GB): $44/mo. medium_3_0: $24/mo (only if
  steady-state CPU fits the burstable baseline — warming burns burst; see the
  burst lesson in `docs/SCALABILITY_ROADMAP.md`). xlarge_3_0: $84/mo.
  Instance snapshot: $0.05/GB-mo (a 160GB image ≈ $8/mo). Stopped instances
  may still incur charges — prefer snapshot → delete for a parked host.
- `fedora.local`: $0 marginal (existing hardware + home internet). Risks: no
  datacenter SLA (a 2026-09-23 outage forced the Lightsail move), workstation
  resource contention, dynamic residential IP (tunnel absorbs it).
- `ec2` (no host exists): rough order — t3.medium on-demand ≈ $30/mo plus
  EBS + data transfer + Elastic IP; burstable-credit behavior like Lightsail
  applies. Quote from current pricing at plan time, not from memory.

## After the move

- Wire the backup strategy on the new prod host (nightly full timer + WAL
  archiving per `docs/DB_BACKUPS.md`) and prove it with a manual run.
- Retire/repoint any cron jobs or watchers that targeted the old host.
- Update `docs/DEPLOYMENT.md` topology (leave uncommitted for review).
- Report: new prod location + versions, row-count verification, backup
  proof, DNS state, source end-state, and current monthly spend delta.
