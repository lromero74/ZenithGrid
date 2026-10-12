"""Parity: demo-RBAC lockdown — require_permission guards on write routes.

Python (app.auth.dependencies.require_permission) and Rust (auth::require_permission)
must agree for every guarded route that both backends serve:

* viewer (user 4: bots:read + games:play)  -> 403, identical response on both
* trader (user 2) and paper_trader (user 8) -> not 403, same status on both
* superuser (user 1)                         -> bypass, not 403, same status on both

Allowed callers send deliberately inert requests (empty body / unknown ids), so the
assertion is "the permission gate opened and both backends reached the same
downstream status" without touching the network or an exchange.
"""

import pytest

import seed

BOT = seed.USER_BOT

# (route key, method, path, body or None, permission guarding it)
CASES = [
    ("PUT /api/bots/rebalancer", "PUT", "/api/bots/rebalancer", {}, "bots:write"),
    ("POST /api/bots/{bot_id}/logs", "POST", f"/api/bots/{BOT}/logs", {}, "bots:write"),
    ("POST /api/bots/{bot_id}/scanner-logs", "POST", f"/api/bots/{BOT}/scanner-logs", {}, "bots:write"),
    ("DELETE /api/bots/{bot_id}/scanner-logs", "DELETE", f"/api/bots/{BOT}/scanner-logs", None, "bots:write"),
    ("POST /api/propguard/{account_id}/reset", "POST", "/api/propguard/999999/reset", None, "bots:write"),
    ("POST /api/transfers", "POST", "/api/transfers", {}, "orders:write"),
    ("DELETE /api/transfers/{transfer_id}", "DELETE", "/api/transfers/999999", None, "orders:write"),
    ("POST /api/positions/panic-sell-send-mfa", "POST", "/api/positions/panic-sell-send-mfa", None, "positions:write"),
    ("POST /api/templates", "POST", "/api/templates", {}, "templates:write"),
    ("PUT /api/templates/{template_id}", "PUT", "/api/templates/999999", {}, "templates:write"),
    ("DELETE /api/templates/{template_id}", "DELETE", "/api/templates/999999", None, "templates:delete"),
    ("POST /api/templates/seed-defaults", "POST", "/api/templates/seed-defaults", None, "templates:write"),
    ("PUT /api/telegram/settings", "PUT", "/api/telegram/settings", {}, "preferences:write"),
    ("DELETE /api/telegram/settings", "DELETE", "/api/telegram/settings", None, "preferences:write"),
    ("POST /api/telegram/test", "POST", "/api/telegram/test", {}, "preferences:write"),
    ("POST /api/sessions/terminate", "POST", "/api/sessions/terminate", {}, "preferences:write"),
    ("POST /api/sessions/terminate-others", "POST", "/api/sessions/terminate-others", None, "preferences:write"),
    ("PUT /api/users/display-name", "PUT", "/api/users/display-name", {}, "preferences:write"),
    ("POST /api/alert-rules", "POST", "/api/alert-rules", {}, "preferences:write"),
    ("PATCH /api/alert-rules/{rule_id}", "PATCH", "/api/alert-rules/999999", {}, "preferences:write"),
    ("DELETE /api/alert-rules/{rule_id}", "DELETE", "/api/alert-rules/999999", None, "preferences:write"),
    ("PUT /api/blacklist/overrides/{symbol}", "PUT", "/api/blacklist/overrides/BTC", {}, "preferences:write"),
    ("DELETE /api/blacklist/overrides/{symbol}", "DELETE", "/api/blacklist/overrides/BTC", None, "preferences:write"),
    ("POST /api/sources/{source_id}/subscribe", "POST", "/api/sources/999999/subscribe", None, "preferences:write"),
    ("POST /api/sources/{source_id}/unsubscribe", "POST", "/api/sources/999999/unsubscribe", None, "preferences:write"),
    ("PUT /api/sources/{source_id}/settings", "PUT", "/api/sources/999999/settings", {}, "preferences:write"),
    ("DELETE /api/sources/{source_id}", "DELETE", "/api/sources/999999", None, "preferences:write"),
    ("PUT /api/news/tts/voice-subscriptions", "PUT", "/api/news/tts/voice-subscriptions", {}, "preferences:write"),
]

IDS = [c[0] for c in CASES]


def call(pair, user_id, case):
    _, method, path, body, _ = case
    kw = {} if body is None else {"json_body": body}
    return pair.call(method, path, token=seed.token(user_id), **kw)


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_viewer_is_forbidden_on_both(pair, case):
    res = call(pair, seed.OTHER_ID, case)
    assert res.py.status == 403, f"python viewer status {res.py.status}"
    res.assert_same()
    assert f"Permission required: {case[4]}" in res.py.json["detail"]


@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.PAPER_ID], ids=["trader", "paper_trader"])
@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_trader_roles_pass_the_gate_on_both(pair, case, user_id):
    res = call(pair, user_id, case)
    assert res.py.status != 403, f"python gate closed: {res.py.body[:200]!r}"
    assert res.rs.status == res.py.status, (
        f"status: python={res.py.status} rust={res.rs.status}\n"
        f"python body={res.py.body[:300]!r}\nrust body={res.rs.body[:300]!r}"
    )


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_superuser_bypasses_on_both(pair, case):
    res = call(pair, seed.ADMIN_ID, case)
    assert res.py.status != 403, f"python gate closed: {res.py.body[:200]!r}"
    assert res.rs.status == res.py.status, (
        f"status: python={res.py.status} rust={res.rs.status}\n"
        f"python body={res.py.body[:300]!r}\nrust body={res.rs.body[:300]!r}"
    )


def test_preferences_write_perm_name_is_shared():
    # One name on both sides: the Rust constant is `auth::perm::PREFERENCES_WRITE`.
    from pathlib import Path

    from app.auth.dependencies import Perm

    rs = (Path(__file__).resolve().parent.parent / "backend-rs/src/auth.rs").read_text()
    assert Perm.PREFERENCES_WRITE.value == "preferences:write"
    assert 'PREFERENCES_WRITE: &str = "preferences:write"' in rs
    for perm in (Perm.BOTS_WRITE, Perm.ORDERS_WRITE, Perm.POSITIONS_WRITE,
                 Perm.TEMPLATES_WRITE, Perm.TEMPLATES_DELETE):
        assert f'= "{perm.value}"' in rs
