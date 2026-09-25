"""Redis must default to a numeric loopback address.

With "localhost", every new pooled connection resolves the name through
asyncio's shared thread pool (loop.getaddrinfo); when that pool is busy the
lookup exceeds the connect timeout, trading-leader lease renewal fails, and the
trader terminates fail-closed (prod: 500 such timeouts in ~28h, 6 restarts).
"""

from urllib.parse import urlparse
import ipaddress

from app.config import Settings


def test_default_redis_url_is_numeric_loopback(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    host = urlparse(Settings(_env_file=None).redis_url).hostname
    assert ipaddress.ip_address(host).is_loopback


def test_explicit_redis_url_still_wins(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://cache.internal:6380/2")
    assert Settings(_env_file=None).redis_url == "redis://cache.internal:6380/2"
