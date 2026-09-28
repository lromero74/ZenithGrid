"""
Tests for app.utils.client_ip — the single authoritative client-IP resolver.

Every IP-keyed control (login/signup/password-reset rate limits, the public
endpoint limiter, intrusion logging / fail2ban) keys on this value, so it must
never be derivable from a header the client writes. The leftmost
X-Forwarded-For entry is exactly that: proxies APPEND, so whatever the client
sent arrives first.
"""

from collections import defaultdict
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from app.middleware import public_rate_limit as public_rate_limit_module
from app.middleware.public_rate_limit import _MAX_REQUESTS, PublicEndpointRateLimiter
from app.utils.client_ip import client_ip_from_request, client_ip_from_scope, resolve_client_ip


def _scope(headers=None, peer="::1"):
    return {
        "type": "http",
        "path": "/api/ticker/BTC-USD",
        "client": (peer, 0) if peer else None,
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or [])],
    }


class TestResolveClientIp:
    def test_cloudflare_header_wins(self):
        """Happy path: Cloudflare overwrites CF-Connecting-IP, so it is authoritative."""
        assert resolve_client_ip("198.51.100.7", "6.6.6.6, 203.0.113.9", "::1") == "198.51.100.7"

    def test_spoofed_leftmost_forwarded_for_is_ignored(self):
        """Security: the client-written leftmost XFF entry must never be the key."""
        assert resolve_client_ip(None, "6.6.6.6, 203.0.113.9", "::1") == "203.0.113.9"

    def test_single_forwarded_for_entry(self):
        """Edge: one hop — the entry the proxy appended is the client."""
        assert resolve_client_ip(None, "203.0.113.9", "127.0.0.1") == "203.0.113.9"

    def test_skips_local_proxy_hops(self):
        """Prod chain: CF appends the client, then nginx appends cloudflared's
        loopback address. Loopback hops are our own proxies, never the client."""
        assert resolve_client_ip(None, "6.6.6.6, 203.0.113.9, ::1", "127.0.0.1") == "203.0.113.9"
        assert resolve_client_ip(None, "203.0.113.9, 127.0.0.1, 127.0.0.1", "127.0.0.1") == "203.0.113.9"

    def test_only_loopback_hops_fall_back_to_peer(self):
        """Edge: a purely local request (health checks) keys on the peer."""
        assert resolve_client_ip(None, "127.0.0.1, ::1", "::1") == "::1"

    def test_unparseable_hop_is_treated_as_client(self):
        """Failure: a garbage rightmost hop is not a trusted proxy; it becomes
        the key rather than letting the walk reach a client-written entry."""
        assert resolve_client_ip(None, "6.6.6.6, not-an-ip", "127.0.0.1") == "not-an-ip"

    def test_blank_headers_fall_back_to_peer(self):
        """Edge: empty/whitespace headers are ignored, not returned as ''."""
        assert resolve_client_ip("  ", " , ", "10.0.0.5") == "10.0.0.5"

    def test_no_headers_and_no_peer_is_unknown(self):
        """Failure: nothing to go on → stable 'unknown' bucket."""
        assert resolve_client_ip(None, None, None) == "unknown"


class TestAdapters:
    def test_scope_adapter_ignores_spoofed_leftmost(self):
        scope = _scope([("X-Forwarded-For", "6.6.6.6, 203.0.113.9")])
        assert client_ip_from_scope(scope) == "203.0.113.9"

    def test_scope_adapter_joins_repeated_forwarded_for_headers(self):
        """Edge: a client-sent XFF plus a proxy-sent XFF header — rightmost across both."""
        scope = _scope([("X-Forwarded-For", "6.6.6.6"), ("X-Forwarded-For", "203.0.113.9")])
        assert client_ip_from_scope(scope) == "203.0.113.9"

    def test_scope_adapter_prefers_cloudflare(self):
        scope = _scope([("CF-Connecting-IP", "198.51.100.7"), ("X-Forwarded-For", "6.6.6.6, 1.1.1.1")])
        assert client_ip_from_scope(scope) == "198.51.100.7"

    def test_scope_adapter_without_client(self):
        assert client_ip_from_scope(_scope(peer=None)) == "unknown"

    def test_request_adapter_matches_scope_adapter(self):
        scope = _scope([("X-Forwarded-For", "6.6.6.6, 203.0.113.9")])
        assert client_ip_from_request(Request(scope)) == client_ip_from_scope(scope) == "203.0.113.9"


class TestConsumersUseResolver:
    @pytest.fixture(autouse=True)
    def _reset(self, monkeypatch):
        """Isolate both the limiter's class-level bucket AND its clock.

        The bucket is shared class state (also reset by sibling test files),
        so clearing it here is necessary but not sufficient: the loop below
        asserts an *exact* pass-through count out of a real `time.time()`
        60s window. A real-world stall of the test process mid-loop (GC,
        OS scheduling, a loaded full-suite run) can age early timestamps
        out of the window and let extra requests through, which is exactly
        the flake this fixture eliminates by freezing/advancing a fake
        clock instead of depending on real wall-clock elapsed time.
        """
        PublicEndpointRateLimiter._ip_timestamps.clear()
        fake_now = {"value": 1_700_000_000.0}

        def _tick():
            fake_now["value"] += 0.001
            return fake_now["value"]

        monkeypatch.setattr(public_rate_limit_module.time, "time", _tick)
        yield
        PublicEndpointRateLimiter._ip_timestamps.clear()

    @pytest.mark.asyncio
    async def test_public_limiter_not_bypassed_by_rotating_spoofed_forwarded_for(self):
        """Security: rotating the client-written XFF must not mint fresh buckets."""
        inner = AsyncMock()
        limiter = PublicEndpointRateLimiter(inner)
        for i in range(_MAX_REQUESTS + 5):
            scope = _scope([("X-Forwarded-For", f"10.9.{i // 256}.{i % 256}, 203.0.113.9")])
            await limiter(scope, AsyncMock(), AsyncMock())
        assert inner.await_count == _MAX_REQUESTS
        assert list(PublicEndpointRateLimiter._ip_timestamps) == ["203.0.113.9"]

    def test_no_private_client_ip_copies_remain(self):
        """Defined once: the old per-module parsers (all trusting leftmost XFF) are gone."""
        from app.auth_routers import helpers
        from app.middleware import intrusion_detect
        assert not hasattr(helpers, "get_client_ip")
        assert not hasattr(intrusion_detect, "_get_client_ip")

    @pytest.mark.asyncio
    async def test_intrusion_detect_logs_resolved_ip(self, monkeypatch):
        """Security: a spoofed XFF must not steer fail2ban at an arbitrary victim IP."""
        from app.middleware import intrusion_detect
        seen = []
        monkeypatch.setattr(intrusion_detect, "_write_log", seen.append)
        monkeypatch.setattr(intrusion_detect, "_ip_attempts", defaultdict(list))
        mw = intrusion_detect.IntrusionDetector(AsyncMock())
        scope = _scope([("X-Forwarded-For", "6.6.6.6, 203.0.113.9")])
        scope["path"] = "/api/x"
        scope["method"] = "GET"
        scope["query_string"] = b"q=union select name from users"
        await mw(scope, AsyncMock(), AsyncMock())
        assert seen, "query-string injection was not logged"
        joined = " ".join(seen)
        assert "203.0.113.9" in joined
        assert "6.6.6.6" not in joined
