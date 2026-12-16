# Production Host Switch Checklist

Canonical end-to-end sequence for moving ZenithGrid production between
hosts, for both promotion and failback. `docs/DEPLOYMENT.md` records host
topology and per-host details; the `switch_bigtruckincrypto_to` skill adds
the decision flow (costing, permission gate), not a second runbook. Keep
this checklist current when a cutover reveals a missing prerequisite.

Current production is **fedora.local** (since 2026-11-21). Lightsail was
deleted that day and its tooling is DORMANT (kept only for a possible
return). `ec2` has no provisioned host: treat it as plan-only.

## Hard invariants (never violate)

- **Never run traders on two hosts at once.** Each host has its own
  Redis, so the trading-leader lease does NOT protect across hosts.
- Migration order: stop source web+trader → dump → restore on target →
  verify counts → start target → verify both health endpoints and fresh
  stream telemetry → flip DNS → confirm public traffic → safe-state the
  source.
- Snapshots are taken AFTER trading stops, with app units disabled, so a
  restored snapshot can never boot into a live trader (no split-brain on
  failback).

## Host delta (source vs target)

| Setting | Lightsail (DORMANT, deleted 2026-11-21) | fedora.local (current production) |
|---------|------------------------------------------|-----------------------------------|
| `DATABASE_URL` host/port | `127.0.0.1:5432` | `127.0.0.1:5433` (zenith-box port; role password is per-host, keep each host's `.env` matched to its own role) |
| `.env.banmonitor` | Identical file, works on both | Untouched original in place |
| Services | System units `zenithgrid-web` / `zenithgrid-trader` | User units under `zenithgrid.target` (`zenithgrid-postgres`, `zenithgrid-redis`, `zenithgrid-web`, `zenithgrid-trader`; the `zenithgrid-local` manager is legacy) |
| Cache | redis-server `:6379` | Valkey `:6379` (same protocol/port) |
| nginx/TLS | `:443` origin cert, Cloudflare full | Plain `:80` behind Cloudflare Tunnel |
| DNS | Cloudflare A records → old Lightsail IP (proxied) | Cloudflare CNAMEs → tunnel subdomain (proxied) for `@`+`www` on both trading domains |

## Steps (as run 2026-09-24, repeated 2026-11-21; use in reverse for any future move)

1. On the source: stop web+trader, then dump the `zenithgrid` database
   (see `docs/DB_BACKUPS.md` for the source of truth; `chmod 600` on any
   local copy, never print secrets or keys).
2. Snapshot discipline: snapshot only AFTER trading stops, with app units
   disabled, so a restored snapshot cannot boot into a live trader.
3. On the target: wake the box, start its Postgres, pull + restore the
   dump, verify row counts (open positions, bots) against pre-stop
   counts, confirm `.env` is still the untouched original.
4. Enable + start the target stack; verify **both** health endpoints
   (`:8100` web, `:8101` trader) report the intended version and roles.
5. Flip the four `@`/`www` Cloudflare records on the two trading domains
   and the `tradebot.romerotechsolutions.com` alias to the target
   ingress, within the operator's approved scope for that fifth alias.
   Confirm public traffic serves from the target.
6. Disable the source units so a restored snapshot cannot come back
   trading.

## Verification (a deploy/switch is not done without this)

- Both `/api/health` endpoints report the intended version and their
  `web` / `trader` roles (unit `active` status alone is insufficient).
- Stream warmup completes or reaches its steady plateau (series ready,
  no gaps, no 429s, evaluations progressing, no new errors); a fresh
  trade is a nice-to-have, never required.
- No flood of blocked evaluation snapshots in the trader log.
