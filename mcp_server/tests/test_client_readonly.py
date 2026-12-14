"""READ-ONLY enforcement: the client can only ever GET, and only ledger GET routes."""

from __future__ import annotations

import pytest

from conftest import Resp, load_ledger
from zenithgrid_mcp import routes
from zenithgrid_mcp.client import ReadOnlyClient
from zenithgrid_mcp.errors import ReadOnlyViolation, SafeToolError

MUTATING = ["POST", "PUT", "PATCH", "DELETE", "post", "Delete", "HEAD", "OPTIONS", "TRACE", "CONNECT", "PROPFIND"]


class TestOnlyGetIsPossible:
    def test_public_surface_has_no_mutating_helpers(self):
        for name in ("post", "put", "patch", "delete", "send", "stream", "head", "options"):
            assert not hasattr(ReadOnlyClient, name), name

    @pytest.mark.parametrize("method", MUTATING)
    @pytest.mark.parametrize("route", sorted(routes.READ_ROUTES))
    async def test_mutating_methods_are_refused_before_any_request_on_every_reachable_route(
        self, client, fake, method, route
    ):
        with pytest.raises(ReadOnlyViolation):
            await client.request(method, route)
        assert fake.requests == []

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    @pytest.mark.parametrize(
        "route", ["/api/bots/{bot_id}/start", "/api/bots/{bot_id}", "/api/positions/{position_id}/limit-close"]
    )
    async def test_mutating_methods_on_known_write_routes_are_refused(self, client, fake, method, route):
        with pytest.raises(ReadOnlyViolation):
            await client.request(method, route, path={"bot_id": 1, "position_id": 1})
        assert fake.requests == []

    @pytest.mark.parametrize("route", ["/api/auth/login", "/api/auth/refresh", "/api/auth/logout"])
    async def test_auth_posts_are_not_reachable_through_the_public_request_method(self, client, fake, route):
        with pytest.raises(ReadOnlyViolation):
            await client.request("POST", route)
        assert fake.requests == []

    async def test_get_of_a_route_outside_the_allowlist_is_refused(self, client, fake):
        for route in (
            "/api/bots/{bot_id}/start",
            "/api/admin/users",
            "/api/positions/{position_id}/close",
            "/etc/passwd",
            "",
        ):
            with pytest.raises(ReadOnlyViolation):
                await client.get(route, path={"bot_id": 1, "position_id": 1})
        assert fake.requests == []

    async def test_allowlist_route_with_get_is_sent_as_get(self, client, fake):
        fake.on("GET", "/api/bots/5", Resp(json={"id": 5}))
        assert await client.get(routes.BOT, path={"bot_id": 5}) == {"id": 5}
        assert [r.method for r in fake.requests if r.url.path == "/api/bots/5"] == ["GET"]

    async def test_redirects_are_never_followed(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(status=307, headers={"location": "https://evil.test/steal"}))
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert "evil.test" not in str(err.value)
        assert [r.url.host for r in fake.requests] == ["zenith.test"]


class TestLedgerCrossCheck:
    def test_every_reachable_route_is_a_get_route_in_the_ledger(self):
        ledger_gets = {r["path"] for r in load_ledger() if r["method"] == "GET"}
        missing = sorted(routes.READ_ROUTES - ledger_gets)
        assert not missing, f"READ_ROUTES not GET routes in parity/route_ledger.json: {missing}"

    def test_internal_identity_route_is_a_ledger_get_too(self):
        ledger_gets = {r["path"] for r in load_ledger() if r["method"] == "GET"}
        assert routes.AUTH_ME in ledger_gets and routes.AUTH_ME in routes.READ_ROUTES

    def test_auth_post_routes_are_exactly_login_and_refresh_and_exist_in_the_ledger(self):
        assert routes.AUTH_POST_ROUTES == frozenset({"/api/auth/login", "/api/auth/refresh"})
        ledger_posts = {r["path"] for r in load_ledger() if r["method"] == "POST"}
        assert routes.AUTH_POST_ROUTES <= ledger_posts

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    async def test_every_ledger_route_is_unreachable_with_a_mutating_method(self, client, fake, method):
        for row in load_ledger():
            with pytest.raises(ReadOnlyViolation):
                await client.request(method, row["path"])
        assert fake.requests == []

    async def test_every_non_get_ledger_only_route_is_unreachable_even_with_get(self, client, fake):
        ledger = load_ledger()
        get_paths = {r["path"] for r in ledger if r["method"] == "GET"}
        write_only = sorted({r["path"] for r in ledger if r["method"] != "GET"} - get_paths)
        assert len(write_only) > 50  # sanity: the ledger really has write routes
        for path in write_only:
            with pytest.raises(ReadOnlyViolation):
                await client.get(path)
        assert fake.requests == []

    def test_no_reachable_route_is_a_destructive_looking_path(self):
        banned = (
            "start",
            "stop",
            "close",
            "cancel",
            "sell",
            "delete",
            "sync-to",
            "panic",
            "liquidat",
            "transfer",
            "execute",
            "run",
            "reset",
            "force",
            "convert",
            "order",
        )
        for route in routes.READ_ROUTES:
            tail = route.rsplit("/", 1)[-1]
            assert not any(tail == b or tail.startswith(b + "-") for b in banned), route


class TestInputValidation:
    async def test_path_params_must_be_plain_positive_ints_or_safe_slugs(self, client, fake):
        for bad in ("1/../2", "1;DROP", "a b", "", "-1", "1\n2", "x" * 100, None, 1.5, True, 0, -3):
            with pytest.raises(SafeToolError):
                await client.get(routes.BOT, path={"bot_id": bad})
        assert fake.requests == []

    async def test_query_values_with_injection_shaped_text_are_refused(self, client, fake):
        # The app's intrusion detection watches query strings and can ban the caller's IP.
        for bad in (
            "a' or '1'='1",
            "<script>",
            "${x}",
            "../../etc",
            "a||b",
            "a&&b",
            "`id`",
            "$(id)",
            "x" * 1300,
            "a b",
        ):
            with pytest.raises(SafeToolError):
                await client.get(routes.BOTS, query={"account_id": bad})
        assert fake.requests == []

    async def test_query_encoding_of_bool_int_and_none(self, client, fake):
        fake.on("GET", "/api/bots/", Resp(json=[]))
        await client.get(routes.BOTS, query={"active_only": True, "account_id": 3, "skip": None})
        request = [r for r in fake.requests if r.url.path == "/api/bots/"][0]
        assert fake.query(request) == {"active_only": "true", "account_id": "3"}
