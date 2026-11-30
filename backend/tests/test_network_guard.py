"""The session network guard: real outbound calls must fail loudly in tests.

Written test-first for F2 (hermeticity). Loopback stays allowed; any other host
raises TestNetworkAttempt and is recorded so the test that made the call fails.
"""

import socket

import pytest


def test_guard_blocks_external_name_resolution(request):
    # the guard records the attempt; clear it so this test's own teardown passes
    with pytest.raises(RuntimeError, match="test attempted real network: example.com"):
        socket.getaddrinfo("example.com", 443)
    request.config._zg_net_violations.clear()


def test_guard_allows_loopback_resolution():
    # must not raise: loopback never leaves the machine
    infos = socket.getaddrinfo("localhost", 80)
    assert infos


@pytest.mark.allow_network
def test_opt_out_marker_restores_real_resolution():
    # opt-out is honoured: the call goes through to the real resolver
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("this-host-does-not-exist.invalid", 443)


def test_numeric_literal_resolution_is_not_network(request):
    # resolving an IP literal does no DNS: it must not be recorded as a leak
    infos = socket.getaddrinfo("100.64.0.1", 80)
    assert infos
    assert request.config._zg_net_violations == []


def test_connect_to_external_literal_is_still_blocked(request):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="test attempted real network: 8.8.8.8"):
            sock.connect(("8.8.8.8", 53))
    finally:
        sock.close()
    request.config._zg_net_violations.clear()
