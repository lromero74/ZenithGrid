# Parity suite (Python v3 vs Rust v4)

Differential tests proving the Rust backend matches the Python backend.

```bash
backend/venv/bin/python3 -m pytest parity -q                 # run everything
backend/venv/bin/python3 -m pytest parity -q --write-ledger  # after porting routes
```

- Narrowing by file (`pytest parity/test_ledger.py`) is fine: route coverage is
  taken from a collect-only child run of the whole suite (conftest `all_items`),
  so the ledger tests give the same verdict as the full run.
- Needs PostgreSQL 16 binaries (Homebrew `postgresql@16` on the Mac) and cargo.
  A throwaway cluster is created in `~/.zenith-parity-pg` on port 55432.
- `schema.sql`: schema-only dump of prod. Refresh after v3 migrations.
- `seed.py`: deterministic rows both backends see. Add what new scenarios need.
- `harness.py`: `pair.call(method, path, token=..., json_body=..., tables=[...])`
  then `.assert_same()`.
- Mark each scenario with `@pytest.mark.covers("METHOD /path", ...)`.
- `safety.py`: hard guards so tests can never reach a live exchange account. Outbound network is blocked for BOTH backends (Python in-process; the Rust subprocess via a blackhole proxy env in `conftest.py`). Never remove it.

Porting a route (TDD): add a scenario with `covers(...)` (red: Rust 404s),
implement it in `backend-rs/`, go green, regenerate the ledger, commit.
