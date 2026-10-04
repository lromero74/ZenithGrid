"""
Demo (Observers/viewer) accounts must not reach strategy/allocation/risk/money endpoints.

Route-level checks: each mutation endpoint below must carry a require_permission
dependency with the expected permission, and that dependency must reject a
viewer-only user (403) while admitting a trader and a superuser.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.auth.dependencies import Perm
from app.main import app

# (method, path, permission(s) required)
LOCKED = [
    # adaptive allocation / rebalancer group settings (the reported hole)
    ("PUT", "/api/bots/rebalancer", {Perm.BOTS_WRITE}),
    # bot crud / control (already gated; regression guard)
    ("POST", "/api/bots/", {Perm.BOTS_WRITE}),
    ("PUT", "/api/bots/{bot_id}", {Perm.BOTS_WRITE}),
    ("DELETE", "/api/bots/{bot_id}", {Perm.BOTS_DELETE}),
    ("POST", "/api/bots/{bot_id}/clone", {Perm.BOTS_WRITE}),
    ("POST", "/api/bots/{bot_id}/start", {Perm.BOTS_WRITE}),
    ("POST", "/api/bots/{bot_id}/stop", {Perm.BOTS_WRITE}),
    ("POST", "/api/bots/{bot_id}/sell-all-positions", {Perm.BOTS_WRITE}),
    ("POST", "/api/bots/{bot_id}/scanner-logs", {Perm.BOTS_WRITE}),
    ("DELETE", "/api/bots/{bot_id}/scanner-logs", {Perm.BOTS_WRITE}),
    ("POST", "/api/bots/{bot_id}/logs", {Perm.BOTS_WRITE}),
    # positions / money movement
    ("PATCH", "/api/positions/{position_id}/settings", {Perm.POSITIONS_WRITE}),
    ("POST", "/api/positions/{position_id}/add-funds", {Perm.POSITIONS_WRITE}),
    ("POST", "/api/positions/{position_id}/force-close", {Perm.POSITIONS_WRITE}),
    ("POST", "/api/positions/panic-sell-send-mfa", {Perm.POSITIONS_WRITE}),
    ("POST", "/api/account/sell-portfolio-to-base", {Perm.ORDERS_WRITE}),
    # account-level risk / ledger / templates
    ("POST", "/api/propguard/{account_id}/reset", {Perm.BOTS_WRITE}),
    ("POST", "/api/propguard/{account_id}/kill", {Perm.BOTS_WRITE}),
    ("POST", "/api/transfers", {Perm.ORDERS_WRITE}),
    ("POST", "/api/transfers/sync", {Perm.ORDERS_WRITE}),
    ("DELETE", "/api/transfers/{transfer_id}", {Perm.ORDERS_WRITE}),
    ("POST", "/api/templates", {Perm.TEMPLATES_WRITE}),
    ("PUT", "/api/templates/{template_id}", {Perm.TEMPLATES_WRITE}),
    ("DELETE", "/api/templates/{template_id}", {Perm.TEMPLATES_DELETE}),
    # shared-login nuisances (preferences:write)
    ("PUT", "/api/telegram/settings", {Perm.PREFERENCES_WRITE}),
    ("DELETE", "/api/telegram/settings", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/telegram/test", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/sessions/terminate", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/sessions/terminate-others", {Perm.PREFERENCES_WRITE}),
    ("PUT", "/api/users/display-name", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/alert-rules", {Perm.PREFERENCES_WRITE}),
    ("PATCH", "/api/alert-rules/{rule_id}", {Perm.PREFERENCES_WRITE}),
    ("DELETE", "/api/alert-rules/{rule_id}", {Perm.PREFERENCES_WRITE}),
    ("PUT", "/api/blacklist/overrides/{symbol}", {Perm.PREFERENCES_WRITE}),
    ("DELETE", "/api/blacklist/overrides/{symbol}", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/backtesting/run", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/backtesting/run-bull-flag-perps", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/backtesting/optimize", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/automation/rules/{rule_id}/test", {Perm.PREFERENCES_WRITE}),
    # content sources / TTS / connection test (preferences:write)
    ("POST", "/api/sources/add", {Perm.PREFERENCES_WRITE}),
    ("DELETE", "/api/sources/{source_id}", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/sources/{source_id}/subscribe", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/sources/{source_id}/unsubscribe", {Perm.PREFERENCES_WRITE}),
    ("PUT", "/api/sources/{source_id}/settings", {Perm.PREFERENCES_WRITE}),
    ("PUT", "/api/news/tts/voice-subscriptions", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/news/tts/prepare", {Perm.PREFERENCES_WRITE}),
    ("POST", "/api/test-connection", {Perm.PREFERENCES_WRITE}),
    # triggers live exchange calls
    ("POST", "/api/account-value/capture", {Perm.ORDERS_WRITE}),
]


def _user(perms, superuser=False):
    perm_objs = [SimpleNamespace(name=str(p)) for p in perms]
    role = SimpleNamespace(permissions=perm_objs)
    group = SimpleNamespace(roles=[role])
    return SimpleNamespace(is_superuser=superuser, groups=[group], id=1)


VIEWER = _user([Perm.BOTS_READ, Perm.POSITIONS_READ, Perm.ORDERS_READ, Perm.ACCOUNTS_READ,
                Perm.REPORTS_READ, Perm.NEWS_READ])
TRADER = _user([p for p in Perm if p.value.split(":")[0] in
                {"bots", "positions", "orders", "accounts", "templates", "preferences"}])


# Mirrors the paper_trader role in migrations/add_rbac_tables.py (+ preferences:write):
# notably no accounts:write.
PAPER_TRADER = _user([p for p in Perm if p.value.split(":")[0] in
                      {"bots", "positions", "orders", "reports", "templates", "preferences"}])


def _find(method, path):
    for r in app.routes:
        if isinstance(r, APIRoute) and method in r.methods and r.path.rstrip("/") == path.rstrip("/"):
            return r
    raise AssertionError(f"route not found: {method} {path}")


def _checkers(route):
    return [d.call for d in route.dependant.dependencies
            if d.call.__qualname__.startswith("require_permission.")]


@pytest.mark.parametrize("method,path,perms", LOCKED)
class TestDemoLockdown:
    @pytest.mark.asyncio
    async def test_viewer_gets_403(self, method, path, perms):
        checks = _checkers(_find(method, path))
        assert checks, f"{method} {path} has no require_permission guard"
        with pytest.raises(HTTPException) as exc:
            for c in checks:
                await c(current_user=VIEWER)
        assert exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_and_superuser_allowed(self, method, path, perms):
        checks = _checkers(_find(method, path))
        for c in checks:
            assert await c(current_user=TRADER) is TRADER
            su = _user([], superuser=True)
            assert await c(current_user=su) is su

    @pytest.mark.asyncio
    async def test_paper_trader_allowed(self, method, path, perms):
        for c in _checkers(_find(method, path)):
            assert await c(current_user=PAPER_TRADER) is PAPER_TRADER

    def test_requires_expected_permission(self, method, path, perms):
        # A user holding every permission EXCEPT the expected one must be rejected.
        others = _user([p for p in Perm if p not in perms])

        async def run():
            for c in _checkers(_find(method, path)):
                await c(current_user=others)

        import asyncio
        with pytest.raises(HTTPException) as exc:
            asyncio.run(run())
        assert exc.value.status_code == 403


class TestViewerStillReads:
    @pytest.mark.parametrize("method,path", [
        ("GET", "/api/bots/rebalancer"),
        ("GET", "/api/bots/"),
        ("GET", "/api/positions/"),
    ])
    @pytest.mark.asyncio
    async def test_viewer_passes_read_guards(self, method, path):
        for c in _checkers(_find(method, path)):
            assert await c(current_user=VIEWER) is VIEWER

    def test_rebalancer_put_rejects_whole_payload_not_per_field(self):
        """Adaptive fields mixed with allowed fields: the single guard rejects the request."""
        route = _find("PUT", "/api/bots/rebalancer")
        assert len(_checkers(route)) == 1
