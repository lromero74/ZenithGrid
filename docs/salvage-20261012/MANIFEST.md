# Worktree salvage archive — 2026-10-12 (muse triage)

All 10 remaining `.claude/worktrees/*` worktrees were removed after this
triage. Every branch tip was already merged into `origin/main` (0 unique
commits) except where noted. What survives here is the **uncommitted WIP**
that was sitting in those worktrees, plus two unmerged doc/format patches.

Future work MUST start on brand-new branches from current `origin/main`
(or `origin/release/v3.x` for Python v3 fixes) and may consult these
patches for intent. Do not apply them blindly — rebase the idea, not the diff.

## Contents

| File | Source worktree / branch | What it is | Suggested home |
|---|---|---|---|
| `agent-a139be-tracked.diff` (337 lines) | `fix/sellable-min-orders` | Uncommitted mods to `buy_decision.py` + `post_admission_checks.py` (sellable-minimum buy floor, on top of WIP commit below) | Fresh branch from `origin/release/v3.x` — ACTIVE SALVAGE (Oct 12) |
| `0001-WIP-*.patch` | `fix/sellable-min-orders` commit `e30f3beb9` | WIP checkpoint: buy floor so base qty never lands under the $1 sell minimum (incident: bot 42, AERO-USDC). Also on `origin/fix/sellable-min-orders` | Same salvage task |
| `agent-a552e1-tracked.diff` (339 lines) | `feature/rust-rbac-parity` | Uncommitted mods to `backend-rs/src/auth.rs` + `routes/alert_rules.rs` (RBAC parity) | Fresh branch from `origin/main`, Rust side |
| `untracked/rbac-test_rbac_lockdown.py` | same | RBAC lockdown parity test | Same |
| `agent-a75ee3-tracked.diff` (483 lines) | `fix/rust-positions-fields` | Uncommitted mods to `deployment/rust/nginx_rust_map.py` + `backend/tests/deployment/test_nginx_rust_map.py` | Fresh branch from `origin/main` |
| `codex-finali-tracked.diff` (187 lines) | `codex/finalizer-throughput-tdd` | Uncommitted mods to `close_finalizer.py` + `supervisor.py` (finalizer throughput; cf. room task `T-finalizer-throughput`, still OPEN) | Fresh branch from `origin/main`; may relate to prod "shadow close capture capacity exhausted" warnings seen Oct 11–12 |
| `pool-tracked.diff` (660 lines) | `fix/pool-pressure` | Uncommitted mods to `database.py` + `buy_executor.py` (pool pressure; base v3.57.20, very stale) | Fresh branch from `origin/release/v3.x`; re-derive, do not apply |
| `untracked/pool-test_pool_priority.py` | same | Pool priority test | Same |
| `reader-tracked.diff` (228 lines) | `fix/reader-size` | Uncommitted mods to `ArticleReaderContext.tsx` (base v3.57.18, stale) | Fresh branch from `origin/main`, frontend |
| `untracked/articleReaderKeepalive.ts`, `untracked/articleReaderSession.ts` | same | Reader keepalive/session helpers | Same |
| `scattered-tracked.diff` (224 lines) | `feature/rust-scattered` | Uncommitted mods to `backend-rs/src/routes/system.rs` + `parity/ledger.py` | Fresh branch from `origin/main` |
| `untracked/scattered-test_scattered.py` | same | Scattered-routes parity test | Same |
| `grok-target-warning.diff` | `grok-evidence-audit` commit `f632b6a92` | Docs: warn against restarting `zenithgrid-local` with per-service layout (not in main docs as of Oct 12) | Verify against current `AGENTS.md`, then apply by hand if still true |
| `untracked/P1D_DEAD_PRODUCTS_DESIGN.md` | `ship/rust-0.9.20` | P1D dead-product handling design note (no code). Directly relevant: prod still 404s STORJ/OMNI/IP-USD (Oct 12) and warmup never completes | P1D rescue task |
| `untracked/hotpin-v3.60.0.conf` | `release-prep/v3.60.0` | Stale nginx hotpin map for v3.60.0 (superseded by v3.62.3) | Reference only |

## Dropped as junk (not archived)

- `backend-rs/target-rbac/`, `backend-rs/target-pf/` (build dirs)
- `release-prep/v3.60.0` worktree `frontend/node_modules/` (regenerable)
- Branches `feature/rust-rbac-parity`, `fix/rust-positions-fields` tip commits:
  pure merges of already-landed work, nothing unique.
