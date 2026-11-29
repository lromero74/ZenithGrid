"""Parity: AUTH batch pin (12 routes stay python-side; 1 released to Rust,
see ledger.RELEASED_TO_RUST).

13 of the 14 were already in ledger.PYTHON_ONLY with documented reasons; this
batch adds the 14th (POST /api/webhooks/tradingview) and pins the outcome:

- Live signed exchange client, sandbox has no network so green can never
  prove live behavior: GET /api/accounts/{account_id}/account-value-summary,
  POST /api/accounts/{account_id}/dust-sweep,
  POST /api/accounts/{account_id}/link-perps-portfolio,
  GET /api/accounts/{account_id}/portfolio, (released to Rust, see above)
  GET /api/accounts/{account_id}/rebalance-status,
  GET /api/accounts/{account_id}/speculative-bucket,
  POST /api/transfers/sync, POST /api/test-connection.
- In-process Python state with no Rust counterpart: GET /api/admin/users
  (websocket presence), GET /api/friends/online (presence + game rooms),
  GET /api/settings (object POST /api/settings mutates — a Rust copy would
  go stale after every update).
- Live-mutating webhook, paper-safe + signed-client scoping unprovable in
  the sandbox: POST /api/webhooks/tradingview feeds the alert through
  process_signal() (real orders), needs the live exchange client plus
  in-process engine state — pinned, not ported.

GET /api/accounts/{account_id}/portfolio left this batch on a deliberate
certified port (T-rust-account-reads-1, see ledger.RELEASED_TO_RUST); the
per-account scoping hard rule applies to its Rust surface, and the pin
itself is enforced by
test_ledger.py::test_client_dependent_routes_stay_python_side (live probe).
"""

import ledger

BATCH = {
    "GET /api/accounts/{account_id}/account-value-summary",
    "POST /api/accounts/{account_id}/dust-sweep",
    "POST /api/accounts/{account_id}/link-perps-portfolio",
    "GET /api/accounts/{account_id}/portfolio",
    "GET /api/accounts/{account_id}/rebalance-status",
    "GET /api/accounts/{account_id}/speculative-bucket",
    "GET /api/admin/users",
    "GET /api/friends/online",
    "GET /api/settings",
    "POST /api/settings",
    "POST /api/test-connection",
    "POST /api/transfers/sync",
    "POST /api/webhooks/tradingview",
}


def test_auth_batch_stays_python_side():
    pinned = BATCH - ledger.RELEASED_TO_RUST
    assert pinned <= set(ledger.PYTHON_ONLY), (
        f"auth batch routes missing from ledger.PYTHON_ONLY: {sorted(pinned - set(ledger.PYTHON_ONLY))}"
    )
    committed = ledger.load()
    flags = {r["method"] + " " + r["path"]: r["rust"] for r in committed["routes"]}
    for key in sorted(pinned):
        assert flags.get(key) is False, f"{key} is marked Rust-served without a proven port"
