"""T-unpin-probe: local-only write routes must be Rust-served (unpinned).

These 20 mutations are DB-local: no live signed exchange client, no
Python-process-local state, no live upstream fetch. Their Rust handlers are
full implementations with parity scenarios, and they enforce the same
require_permission checks as Python — so they must NOT sit in
ledger.PYTHON_ROUTED. The ledger comment block documents the pinned remainder
(trading-path owner rule, perps live-fetch batch, capacity process state,
plus engine/safety-adjacent mutations).
"""

import ledger

UNPINNED_LOCAL = {
    "POST /api/alert-rules",
    "DELETE /api/alert-rules/{rule_id}",
    "PATCH /api/alert-rules/{rule_id}",
    "DELETE /api/blacklist/overrides/{symbol}",
    "PUT /api/blacklist/overrides/{symbol}",
    "POST /api/bots/{bot_id}/logs",
    "DELETE /api/bots/{bot_id}/scanner-logs",
    "POST /api/bots/{bot_id}/scanner-logs",
    "PUT /api/news/tts/voice-subscriptions",
    "DELETE /api/sources/{source_id}",
    "PUT /api/sources/{source_id}/settings",
    "POST /api/sources/{source_id}/subscribe",
    "POST /api/sources/{source_id}/unsubscribe",
    "DELETE /api/telegram/settings",
    "PUT /api/telegram/settings",
    "POST /api/telegram/test",
    "POST /api/templates",
    "DELETE /api/templates/{template_id}",
    "PUT /api/templates/{template_id}",
    "PUT /api/users/display-name",
}


def test_unpinned_local_routes_are_rust_served():
    committed = ledger.load()
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(UNPINNED_LOCAL - set(flags))
    assert not missing, f"unpinned-local routes missing from ledger: {missing}"
    not_rust = sorted(k for k in sorted(UNPINNED_LOCAL) if not flags[k]["rust"])
    assert not not_rust, f"local-only routes still not Rust-served: {not_rust}"
    still_pinned = sorted(k for k in sorted(UNPINNED_LOCAL) if flags[k]["pinned"])
    assert not still_pinned, f"local-only routes still pinned: {still_pinned}"
