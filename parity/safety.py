"""Hard guards: parity/dev tests must never touch a live exchange account.

1. Credentials: every exchange/AI/cloud credential variable is removed from
   the environment both backends see, and the suite refuses to start if one
   survives.
2. Database: the suite refuses to start unless DATABASE_URL points at the
   throwaway parity cluster (127.0.0.1:PARITY_PG_PORT) — never a real DB,
   which holds encrypted live exchange keys.
3. Network blocked for BOTH backends: in-process, every non-loopback
   connection or DNS lookup raises (Python); the Rust subprocess gets a
   blackhole HTTP(S)_PROXY (conftest.BLACKHOLE_PROXY_ENV, honoured via
   reqwest's system-proxy feature) so outbound calls fail fast, with
   loopback exempt. It also receives no credentials and only the parity DB,
   and the seed contains no exchange accounts with keys.
   test_news.py::test_rust_process_cannot_reach_the_internet guards this.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket

import pgcluster

CREDENTIAL_PATTERN = re.compile(
    r"(COINBASE|BYBIT|BINANCE|KRAKEN|MT5|PROP|DEX|ETHEREUM|WALLET|ANTHROPIC|OPENAI|GEMINI|GROK|GROQ|MUSE"
    r"|AWS|SES|SMTP|TELEGRAM|GIPHY)|(_API_KEY|_API_SECRET|_SECRET_KEY|_PRIVATE_KEY|_PASSWORD|_TOKEN)$",
    re.IGNORECASE,
)
ALLOWED_SECRETS = {"JWT_SECRET_KEY"}  # parity-only value, set by conftest


def scrub_environment() -> list[str]:
    removed = [k for k in list(os.environ) if CREDENTIAL_PATTERN.search(k) and k not in ALLOWED_SECRETS]
    for k in removed:
        del os.environ[k]
    return removed


def assert_safe_environment() -> None:
    leftovers = [k for k in os.environ if CREDENTIAL_PATTERN.search(k) and k not in ALLOWED_SECRETS]
    assert not leftovers, f"credential variables present in parity env: {leftovers}"
    url = os.environ.get("DATABASE_URL", "")
    assert f"127.0.0.1:{pgcluster.PORT}/zenith_parity" in url, (
        "parity suite must run against the throwaway parity cluster only"
    )


def _is_loopback(host) -> bool:
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_getaddrinfo = socket.getaddrinfo


def _guard_addr(sock, address):
    if sock.family == socket.AF_UNIX:
        return
    host = address[0] if isinstance(address, tuple) else address
    if not _is_loopback(host):
        raise ConnectionRefusedError(f"parity safety: outbound connection to {host!r} blocked")


def _connect(self, address):
    _guard_addr(self, address)
    return _real_connect(self, address)


def _connect_ex(self, address):
    _guard_addr(self, address)
    return _real_connect_ex(self, address)


def _getaddrinfo(host, *args, **kwargs):
    if isinstance(host, bytes):
        host = host.decode()
    if not _is_loopback(host):
        raise socket.gaierror(f"parity safety: DNS lookup for {host!r} blocked")
    return _real_getaddrinfo(host, *args, **kwargs)


def block_outbound_network() -> None:
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.getaddrinfo = _getaddrinfo
