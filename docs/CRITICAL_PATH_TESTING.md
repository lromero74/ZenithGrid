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

## What "success" means for a deploy

Green selected tests are necessary, not sufficient. A deploy succeeds when, on
production:

1. trading is happening (fresh trades, evaluations not blocked),
2. the stream warmup actually completes, and
3. the specific change is verified working.
