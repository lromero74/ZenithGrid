# Critical-path testing

Before a deploy we run the tests on the critical path of what changed, not the
whole suite (about 7 minutes and 10k tests). Which tests that is must be a
**code decision**: `scripts/select_tests.py` reads the modified files from git
and maps them to tests through a dependency graph. The full suite stays
available whenever someone wants it for their own assurance.

```bash
python3 scripts/select_tests.py                  # show the selection vs origin/release/v3.x (+ uncommitted work)
python3 scripts/select_tests.py --run            # run it
python3 scripts/select_tests.py --base v3.57.2   # everything changed since a release
python3 scripts/select_tests.py --files a.py b.ts
python3 scripts/select_tests.py --full --run     # every suite (backend, frontend, Rust, parity)
python3 scripts/select_tests.py --full --run --only rust   # one suite at a time (CI runs each full-mode suite as its own step; per-suite timing goes to the job summary)
python3 scripts/select_tests.py --verify         # run the full backend suite once and report
                                                  # any failure the selection would have missed
```

Exit status: `0` selected (and passed, with `--run`); `1` a selected suite
failed; `2` the change is not covered (see below).

## The dependency graph

Two layers, both maintained in the repository:

1. **Backend Python: derived live, so it cannot go stale.** Every module in
   `backend/app` and `backend/tests` is parsed with `ast`. An edge exists when
   one module imports another (absolute or relative, including the parent
   packages an import executes) or names it in a string such as
   `patch("app.services.x.fn")`. A changed module selects every test file that
   reaches it transitively. Leaf changes select their area (a market-stream
   module selects about 30 of 460 test files); foundational modules (config,
   models, time utilities) select most of the suite, which is the honest
   critical path for them.
2. **Everything else: `scripts/test_paths.toml`.** Ordered glob rules map
   paths to suites: `frontend/src/**` runs `vitest related` on the changed
   files, `backend-rs/**` runs the cargo suite, `parity/**` the parity suite,
   `deployment/**` the deployment tests, `scripts/**` and migrations run the
   tests that mention the file, documentation needs nothing.

## Aggregates: tests the import graph can never select

Some tests assert an invariant over the *whole* tree instead of importing the
modules they depend on — a file-size ratchet, an import-cycle/layering guard,
a symbol-registry snapshot, a "no write route uses the cached auth dependency"
scan. There is no import edge from the changed module to these tests, so the
import graph alone would miss them regardless of how thorough it is.

`scripts/test_paths.toml` has an `[[aggregate]]` table for exactly this: each
entry is `{ globs = [...], tests = [...], suite = ... }` (`suite` defaults to
`backend`). Any changed path matching an aggregate's globs adds its `tests`
to that suite's selection, on top of whatever the import graph and the
ordered `[[rule]]` table already picked (including for `backend/app/**`
python, which today goes only through the import graph). Currently declared:

- `backend/app/**` → `test_file_sizes.py`, `test_import_graph.py`,
  `test_auth_dependencies.py` (its `test_cached_dep_never_guards_writes`
  walks every app module for a decorator pattern).
- `backend/app/**` + `scripts/symbol_registry.py` + `docs/symbol_registry.json`
  → `test_symbol_registry.py`.
- `frontend/src/**` → `src/test/fileSizes.test.ts` (suite `frontend`): the
  size test walks the tree instead of importing it, so `vitest related`
  can never select it on its own. Named explicitly, `related` self-selects
  it.

Some tests that scan broadly are *not* declared, because they're already
reached correctly: `test_pagination_bounds.py`, `test_reports_router*.py`, and
`test_main_single_user_mode.py` walk `app.routes`, but only ever through
`app.main` — and every live route module is transitively imported by
`app.main`, so the import graph's dependents() traversal already reaches them
for any change that could affect what they check. These, plus a couple of
tests that load one specific script by its own name (already covered by the
`scripts/**` rules), are listed in `[exempt]` with a one-line reason instead.

**Discovery guard.** `backend/tests/test_select_tests.py::TestDiscoveryGuard`
scans every `backend/tests/**/test_*.py` for the markers above (`.rglob(`,
`os.walk(`, `glob.glob(`, `.iterdir(`, `walk_packages`, loading a file under
`scripts/` by path, or iterating `app.routes`/`app.router.routes`) and fails,
listing the offender, if it's neither declared under an `[[aggregate]]` nor
present in `[exempt]` with a non-empty reason. Add a new tree-walking test by
declaring it in one of those two places in the same commit.

## Parity golden freshness tests

`parity/**/test_*.py` tests that run a `parity/**/gen_*.py` generator through
a subprocess (the `test_*_fixture_is_current` family) have no import edge to
`backend/app`, so the selector links them by code: each generator's transitive
`backend/app` import closure (including sibling generators it imports) is
computed from the same live import graph, and every parity test function that
names that `gen_*.py` file is selected, as a specific node id, when a module
in the closure changes. A module reached only this way is not "uncovered". A
changed file under `parity/` still runs the whole parity suite.

The same gap exists for tooling scripts that tests load by path
(`spec_from_file_location(..., ROOT / "scripts" / "x.py")`, a subprocess run, or
reading the file). Each non-test `*.py` under `scripts/`, `deployment/` and
`parity/` (except `gen_*`, handled above) gets the same transitive
`backend/app` closure, computed by the one shared `script_closures` helper, and
every backend or parity test file with a string constant naming that file
(whole-filename match) is selected when a module in the closure changes (v3.64.10:
a `_to_record` rename broke a recovery script and its path-loading test, and no
gate selected it). A module reached only this way is not "uncovered".

## Guards that keep it honest

- **Uncovered:** a changed backend module that no test reaches (or a script or
  migration that no test mentions) fails the selection with exit `2`. Write the
  test (TDD) rather than passing `--allow-uncovered`.
- **Unmapped:** a path that matches no rule fails with exit `2`. Extend
  `test_paths.toml`; do not guess.
- **Deleted modules and shared fixtures** (`conftest.py`, requirements, pytest
  config) select the whole backend suite.
- The selector's own behaviour is pinned by `backend/tests/test_select_tests.py`,
  which is selected whenever the selector or its rules change.
- **`--verify`:** runs the full backend suite once and prints `MISSED: <path>`
  for every failing test file the current selection would not have run, then
  exits `1` if any were missed. Use it when you're not sure a new aggregate or
  rule is complete — it's the ground-truth check the discovery guard exists to
  make unnecessary in the common case.

## Full-suite runs in CI

- A manual dispatch of the ci workflow on main runs the full suite (select_tests.py --full).
- Each suite (backend, frontend, rust, parity) is its own workflow step named "Full suite - <name>", so the run page shows progress per suite.
- A later suite still runs if an earlier one failed.
- After each suite the selector prints a line like "rust: ok in 2.1 min" and appends it to the GitHub job summary, so a suite that becomes slow shows up run over run.
- The Rust and parity suites need initdb/pg_ctl (the runner's preinstalled PostgreSQL, put on PATH by a setup step) and redis-server (installed by that same step).

## What "success" means for a deploy

Green selected tests are necessary, not sufficient. A deploy succeeds when, on
production:

1. trading is happening (fresh trades, evaluations not blocked),
2. the stream warmup actually completes, and
3. the specific change is verified working.
