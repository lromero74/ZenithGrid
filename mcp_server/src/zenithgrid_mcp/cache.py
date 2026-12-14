"""Short TTL cache so a chatty model cannot hammer the app (and, through it, the exchange)."""

from __future__ import annotations

import copy
import time
from collections import OrderedDict
from typing import Any, Callable, Mapping

CacheKey = tuple


def make_key(user_key: str, path: str, query: Mapping[str, Any] | None) -> CacheKey:
    """Key = user + concrete path + sorted non-null query. Two users NEVER share an entry."""
    items = tuple(sorted((str(k), str(v)) for k, v in (query or {}).items() if v is not None))
    return (user_key, path, items)


class TTLCache:
    def __init__(
        self,
        ttl_seconds: float,
        *,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[CacheKey, tuple[float, Any]] = OrderedDict()

    def get(self, key: CacheKey) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._entries[key]
            return None
        return copy.deepcopy(value)

    def set(self, key: CacheKey, value: Any) -> None:
        self._entries[key] = (self._clock() + self._ttl, copy.deepcopy(value))
        self._entries.move_to_end(key)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)
