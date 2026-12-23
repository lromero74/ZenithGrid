# Testing

## Test-Driven Development

**Write the test BEFORE the implementation. No exceptions.**

### TDD Cycle
1. **Write a failing test** — define the expected behavior
2. **Watch it fail** — confirm the test actually tests something
3. **Write minimal code** — just enough to make the test pass
4. **Refactor** — improve code while keeping tests green
5. **Repeat** — one test at a time

### Test Structure
```
backend/tests/
├── conftest.py                    # Shared fixtures (db session, test client, mock exchange)
├── test_<module>.py               # Mirrors backend/app/ structure
├── routers/
│   └── test_<router>.py           # Endpoint tests
├── services/
│   └── test_<service>.py          # Business logic tests
├── strategies/
│   └── test_<strategy>.py         # Strategy calculation tests
└── exchange_clients/
    └── test_<client>.py           # Exchange integration tests
```

### Test Requirements
Every new feature, endpoint, or bug fix MUST include:
- At least 1 **happy path** test (expected use)
- At least 1 **edge case** test (boundary conditions)
- At least 1 **failure case** test (invalid input, error handling)

### Running Tests

**Before a deploy, run the critical path, chosen by code** (Louis, 2026-09-27):
`python3 scripts/select_tests.py --run` maps the modified files (git) to the
tests that reach them through the live import graph plus
`scripts/test_paths.toml`, and fails on untested or unmapped changes. The full
suite (`--full --run`) is for on-demand assurance. See
[docs/CRITICAL_PATH_TESTING.md](../CRITICAL_PATH_TESTING.md). A deploy
succeeds only when stream warmup completes or reaches its steady plateau, and the
change is verified working; green tests alone are not success. A fresh trade is a
nice-to-have, never required (the account has little free money).

```bash
# All tests
cd /home/louis/ZenithGrid/backend && ./venv/bin/python3 -m pytest tests/ -v

# Specific test file
./venv/bin/python3 -m pytest tests/test_grid_calculations.py -v

# With coverage
./venv/bin/python3 -m pytest tests/ --cov=app --cov-report=term-missing
```

### Test Conventions
- Use `pytest` fixtures for setup (shared fixtures in `conftest.py`)
- Use `pytest.approx()` for floating point comparisons
- Use `pytest.raises()` for expected exceptions
- Mock external services (exchange APIs, AI providers) — never hit real APIs in tests
- Test names: `test_<what>_<condition>_<expected>` (e.g., `test_grid_calculation_negative_range_raises_error`)
- Group related tests in classes (e.g., `class TestArithmeticGrid`)

### What NOT to Test
- Third-party library internals
- SQLAlchemy/FastAPI framework behavior
- Trivial getters/setters with no logic

### Coverage Enforcement
The `test-auditor` agent is called automatically after features are implemented. It scans for modules without corresponding test files, identifies gaps, and writes missing tests with appropriate mocks. No code ships without test coverage.

## Further test rules

- The suite stays green with no Redis, no `.env` and any timezone (use `asyncio.run`, not
  `get_event_loop`; UTC timestamps in tests). Use `app.utils.timeutil.utcnow()` / `utcfromtimestamp()`, never
  `datetime.utcnow()`.
- Warnings are failures: fix the root cause of any warning a test run emits instead of calling it
  pre-existing. Any red or warning you see in a gate gets a fix task immediately.
- Python always runs from `backend/venv/bin/python3` (`-m pip`, never bare `pip`).
