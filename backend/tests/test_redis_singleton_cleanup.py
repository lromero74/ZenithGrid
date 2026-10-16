"""The shared Redis singleton must not leak open sockets across tests.

Background: app.redis_client.get_redis() memoizes one client with a real
connection pool. Tests exercising unpatched code paths (rate limiting, ATR
maps, stream health) create it against the local Redis and nothing ever
closed it — sockets died at GC time inside whatever test ran next, failing
random victims under -W error (PytestUnraisableExceptionWarning).

The autouse fixture in conftest closes the singleton after every test.
These two ordered tests prove it: the first deliberately dirties the
singleton (real ping, left open); the second asserts it is gone.
"""

import pytest
from redis.exceptions import ConnectionError

import app.redis_client as redis_client


async def test_1_singleton_left_open_on_purpose():
    try:
        await (await redis_client.get_redis()).ping()
    except ConnectionError:
        pytest.skip("no local Redis on 6379 — nothing to leak")


async def test_2_singleton_closed_between_tests():
    assert redis_client._redis is None
