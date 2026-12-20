# Member C — codebase fit / minimal change

Question: what does the mechanism cost in THIS codebase, and where
exactly does it land?

Facts established from the code:

- There are effectively FOUR consumers of "newest release": the Rust
  backend (`backend-rs/src/version.rs`, production-served), the Python
  mirror (`backend/app/routers/system_router.py`), zgctl's
  stale-deploy guard (`deployment/zgctl.py`, `newest_release_tag()`),
  and the desktop installer (`installer/engine.py`,
  `check_for_update()`). A hold that misses any one of them leaks or
  contradicts itself.
- Pointer location: `deployment/release-channel.json` — NOT the repo
  root. zgctl's `plan_for_paths()` sends unowned non-ignored paths to
  web+trader restarts, and `deployment/services.toml` already ignores
  `deployment/*`, so pointer-only commits cause no service restarts.
- Read path is git, not HTTPS: installs already fetch tags inside the
  changelog rebuild; the pointer rides the same fetch and is read from
  the fetched `origin/main` ref (`git show
  origin/main:deployment/release-channel.json`) inside the existing
  30-second latest-tag cache. No new network path, no per-request
  fetch.
- zgctl must be taught the pointer, or the correct operator action
  (deploy the last good release) would need a standing `--allow-stale`.
- Parity-test warning: `parity/test_system.py` runs both backends
  against the SAME real worktree git metadata — there is no fixture
  mechanism for a held tag. The design answer is a pure cap function,
  unit-tested in both languages over the same case table; the existing
  parity root/changelog agreement tests then hold by construction
  (both backends cap identically).

Recommendation: the same hybrid, phased — Phase 1 now: the process
rule written into the ship steps plus the tiny installer
prerelease-filter fix. Phase 2 on the next routine train: the pointer.
