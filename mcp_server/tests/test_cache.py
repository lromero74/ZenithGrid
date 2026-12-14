"""TTL cache: expiry, keying (user + path + query), bounds."""

from __future__ import annotations

import pytest

from zenithgrid_mcp.cache import TTLCache, make_key


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestTTLCache:
    def test_hit_within_ttl_and_miss_after(self):
        clock = Clock()
        cache = TTLCache(ttl_seconds=25, clock=clock)
        key = make_key("7", "/api/accounts", {})
        assert cache.get(key) is None
        cache.set(key, {"v": 1})
        clock.now += 24.9
        assert cache.get(key) == {"v": 1}
        clock.now += 0.2
        assert cache.get(key) is None

    def test_entries_are_returned_as_independent_copies(self):
        cache = TTLCache(ttl_seconds=25, clock=Clock())
        key = make_key("7", "/api/accounts", {})
        cache.set(key, {"v": [1, 2]})
        first = cache.get(key)
        first["v"].append(3)
        assert cache.get(key) == {"v": [1, 2]}

    def test_max_entries_evicts_oldest(self):
        cache = TTLCache(ttl_seconds=25, max_entries=3, clock=Clock())
        for i in range(5):
            cache.set(make_key("7", f"/p{i}", {}), i)
        assert cache.get(make_key("7", "/p0", {})) is None
        assert cache.get(make_key("7", "/p1", {})) is None
        assert cache.get(make_key("7", "/p4", {})) == 4

    def test_ttl_must_be_positive(self):
        with pytest.raises(ValueError):
            TTLCache(ttl_seconds=0)


class TestMakeKey:
    def test_different_users_never_share_a_key(self):
        assert make_key("7", "/api/accounts", {}) != make_key("8", "/api/accounts", {})

    def test_different_paths_and_queries_differ(self):
        assert make_key("7", "/api/bots/", {}) != make_key("7", "/api/positions/", {})
        assert make_key("7", "/api/bots/", {"account_id": 1}) != make_key("7", "/api/bots/", {"account_id": 2})

    def test_query_order_and_none_values_do_not_matter(self):
        a = make_key("7", "/api/bots/", {"a": 1, "b": 2, "c": None})
        b = make_key("7", "/api/bots/", {"b": 2, "a": 1})
        assert a == b

    def test_bool_and_string_forms_are_distinguished_only_by_value(self):
        assert make_key("7", "/x", {"f": True}) == make_key("7", "/x", {"f": True})
        assert make_key("7", "/x", {"f": True}) != make_key("7", "/x", {"f": False})
