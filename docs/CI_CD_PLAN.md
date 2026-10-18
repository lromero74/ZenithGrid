# CI/CD Plan — v3 Python line first (2026-10-13, Louis-approved)

## Decisions (locked)

- **Runners:** self-hosted GitHub Actions runner on `fedora.local` (GitHub-hosted
  runners cannot reach fedora: T-Mobile CGNAT, no inbound; ingress is the
  outbound-only Cloudflare Tunnel).
- **Deploy gate:** pushing a `v3.*` tag to `release/v3.x` auto-deploys to prod.
- **Scope:** v3 Python line first. Rust (`rust-*` tags, `:8200` activation) follows
  once the v3 flow is proven.

## Why

Manual releases drift: `main` and `release/v3.x` diverge (SO per-order landed on
`main` only and needed a hand backport for v3.62.17), and merged work sits
undeployed. The pipeline makes `release/v3.x` the single v3 source of truth:
PR in → CI green → merge → tag → prod, with no human release engineering.

## Architecture

```
PR to release/v3.x ──▶ ci-v3.yml (gates, blocks merge on red)
merge to release/v3.x ──▶ auto-tag job ──▶ v3.* tag ──▶ release-v3.yml (deploy + verify)
release/v3.x ──▶ forward-merge job ──▶ main (automated, conflicts page the room)
```

No agent or human action exists between merge and prod. Nobody has to remember
anything: the only manual act in the whole flow is merging the PR (and that is
where review already happens). Tagging is mechanical, so the pipeline does it.

Runner: `~/actions-runner` on fedora.local, user-scope systemd unit
(`actions-runner.service`, active+enabled), labels `[self-hosted, fedora, v3]`.
Runs jobs inside the existing `zenith-box` distrobox context where the app
expects to live (same Python/Node as prod). One job at a time (`max-parallel: 1`)
— the box is also the prod host; CI must not starve the trader.

## Workflows

### `ci-v3.yml` (on push + pull_request targeting `release/v3.x`)

1. `flake8 --max-line-length=120` (whole backend tree, zero warnings).
2. Critical path by code: `python3 scripts/select_tests.py --run`
   (docs/CRITICAL_PATH_TESTING.md). Full suite stays on-demand (`--full --run`).
3. `npx tsc --noEmit` + focused `vitest` for touched frontend areas.
4. `python3 scripts/symbol_registry.py --verify` (snapshot cannot drift).
5. Fast parity smoke only (full 40-min parity stays manual/on-demand; two full
   suites must never run concurrently — see HANDOFF coordination notes).

### auto-tag job (on push to `release/v3.x`, after `ci-v3.yml` is green)

1. Compute the next version by inferring the bump from the change itself
   (Conventional Commits on the PR title, enforced by a `ci-v3.yml` gate):
   `fix:`/`perf:`/`refactor:`/`docs:`/`chore:` → patch; `feat:` → minor;
   `!` suffix or `BREAKING CHANGE:` footer → major. Unparseable title → patch
   (fail-safe: the release is never blocked on a missing convention), and a
   `release:minor` / `release:major` PR label overrides the inference when a
   human disagrees. Rationale: labels-only rot (everyone forgets, everything
   ships patch); titles are already written for review, so parsing them costs
   nothing and the version tells the truth about what merged.
2. Create the tag on the merge commit (`vX.Y.Z`, three-part, no suffixes) and push
   it. That push is what fires `release-v3.yml`. The job is idempotent: if the
   merge commit already carries a `v3.*` tag, it does nothing (audit invariant:
   every merge commit on `release/v3.x` carries exactly one `v3.*` tag).
3. Frontend-only changes still get a tag; the deploy step restarts only what the
   release changed (`deployment/services.toml`), so a UI-only merge costs no
   trader restart and no warmup.

Honest cost note: every backend merge restarts the trader (~2h warmup). Two
merges 10 minutes apart therefore mean ~4h to full warmup — the deploy lock
serializes them (queue, never parallel restarts) rather than skipping any. If
merge frequency ever makes that queue absurd, the fix is a debounce window in
this job (still automatic), not a return to remembering.

### `release-v3.yml` (on `v3.*` tag push)

1. Re-run the `ci-v3.yml` gate set at the tag sha (tags must never outrun CI).
2. Acquire the deploy lock (file lock on the host; concurrent tag pushes queue,
   never stack trader restarts).
3. Deploy: `python3 deployment/zgctl.py deploy <tag> --yes` (docs/DEPLOYMENT.md).
4. Verify **both** `:8100/api/health` (web) and `:8101/api/health` (trader) report
   the tag. Unit `active` alone is insufficient.
5. Warmup: `python3 scripts/watch_warmup.py --log /tmp/warmup-<tag>.log` until exit 0.
6. Trading check: fresh rows in `trading.trades`, no flood of evaluation-blocked
   lines in the trader log (AGENTS.md deploy-success definition).
7. Post the result to the room (`release --done` line + HANDOFF entry). On any
   failure: page the room, do NOT auto-roll-forward; rollback = deploy previous
   tag through the same workflow (one button: re-push the old tag... defined at
   implementation time, must not restart the trader twice).

## Warmup-aware deploy (required behavior, TDD'd in `zgctl` or its wrapper)

- Before restarting the trader, read its `started_at` + warmup progress. If a
  release restarted it in the last ~30 min and the new tag is not urgent, the
  job waits on the lock instead of stacking restarts (HANDOFF "Concurrent
  shippers" rules, now enforced in code, not convention).
- Never deploy Python while a Rust activation is running (live smoke hits :8100).

## Branch protection (repo settings, needs Louis or an admin token)

- `release/v3.x`: require `ci-v3.yml` green, no direct pushes (PRs only), require
  linear history or `--no-ff` merges per repo rule (new work in dev branches,
  never commit directly).
- `main`: unchanged (forward-merge job handles it).

## Kills the backport class of work

Rule, enforced by the pipeline shape: v3 fixes branch from and merge into
`release/v3.x`. `main`-only v3 code stops happening because there is no manual
release path that rewards it. The v3.62.17 SO backport is the last manual one.

## Migration

1. Land this spec (docs only, no behavior change).
2. Next free worker slot: install runner on fedora + `ci-v3.yml` (read-only safe).
3. Prove CI on a test PR, then enable branch protection.
4. `release-v3.yml` in dry-run mode (all steps except the actual restart) for one
   release, then live. v3.62.17 ships manually first — it must not wait for this.
5. Rust pipeline (`rust-*` tags → build → `:8200` smoke → activate/rollback) as
   the follow-up task.

## Acceptance

- A test PR to `release/v3.x` with a red gate cannot merge (protection enforced).
- Pushing `v3.*` takes prod to that version with zero SSH-by-hand steps, both
  health endpoints reporting the tag, warmup completing, trading observed.
- Two tags pushed 5 minutes apart produce one deploy after the other, never two
  concurrent trader restarts.
- Merge-to-prod needs zero remembering: merge a PR, and the tag + deploy happen
  on their own. Audit with `git log --merges origin/release/v3.x` vs `git tag`:
  every merge commit carries exactly one `v3.*` tag, and prod reports the newest.
- Full `cargo test` / full parity suite are NOT in CI (documented exclusion:
  disk + 40-min runtime + no-parallel-suites rule).
