"""Request both backends and compare. See conftest.py for the setup."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

import httpx

import pgcluster

# Headers whose values must match exactly between the backends.
COMPARED_HEADERS = (
    "content-type",
    "www-authenticate",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "retry-after",
    "content-disposition",
    "cache-control",
    "pragma",
    "expires",
)

MISSING = object()


@dataclass
class Side:
    status: int
    headers: dict
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body) if self.body else None

    def is_json(self) -> bool:
        return self.headers.get("content-type", "").startswith("application/json")


RBAC_GAP = (
    "v3.60.0 demo lockdown: viewer/non-trader gets 403 on Python; the Rust RBAC "
    "port (require_permission) is pending, route pinned to Python in nginx"
)


@dataclass
class Result:
    py: Side
    rs: Side
    py_db: Optional[dict] = None
    rs_db: Optional[dict] = None
    ignore: set = field(default_factory=set)
    unordered: frozenset = frozenset()

    def assert_rbac_gap(self, reason: str = "") -> "Result":
        """Expected divergence: Python (v3.60.0 demo lockdown) denies a user
        without the route's write permission with 403, while Rust has no
        require_permission port yet and still serves it. Fails as soon as Rust
        ports the check (statuses agree), so the gap cannot linger unnoticed.
        The route is pinned to Python in nginx (parity/ledger.py PYTHON_ROUTED)
        until the Rust RBAC port lands; replace this call with assert_same()."""
        assert self.py.status == 403, (
            f"expected Python 403 (RBAC), got {self.py.status}: {self.py.body[:300]!r}"
        )
        assert not (self.rs.status == 403 and self.rs.body == self.py.body), (
            "Rust now matches the permission denial: switch this scenario back to assert_same()"
        )
        return self

    def assert_same(self) -> "Result":
        assert self.rs.status == self.py.status, (
            f"status: python={self.py.status} rust={self.rs.status}\n"
            f"python body={self.py.body[:500]!r}\nrust body={self.rs.body[:500]!r}"
        )
        for h in COMPARED_HEADERS:
            assert self.rs.headers.get(h) == self.py.headers.get(h), (
                f"header {h}: python={self.py.headers.get(h)!r} rust={self.rs.headers.get(h)!r}"
            )
        if self.py.is_json():
            py_body = _strip(self.py.json, self.ignore, unordered=self.unordered)
            rs_body = _strip(self.rs.json, self.ignore, unordered=self.unordered)
            assert rs_body == py_body, _diff("body", py_body, rs_body)
        else:
            assert self.rs.body == self.py.body, "non-JSON bodies differ"
        if self.py_db is not None:
            assert self.rs_db == self.py_db, _diff("database", self.py_db, self.rs_db)
        return self


def _strip(value: Any, ignore: set, path: str = "", unordered: frozenset = frozenset()) -> Any:
    """Replace ignored JSON paths (dotted, `*` for any list index) with a
    marker; sort lists at ``unordered`` paths (Python builds some from sets,
    so their order is hash-seed dependent and not part of the contract)."""
    if path and path in ignore:
        return "<ignored>"
    if isinstance(value, dict):
        return {k: _strip(v, ignore, f"{path}.{k}" if path else k, unordered) for k, v in value.items()}
    if isinstance(value, list):
        items = [_strip(v, ignore, f"{path}.*" if path else "*", unordered) for v in value]
        if path in unordered:
            items.sort(key=lambda x: json.dumps(x, sort_keys=True, default=str))
        return items
    return value


def _diff(what: str, py: Any, rs: Any) -> str:
    return (
        f"{what} differs\n--- python\n{json.dumps(py, indent=1, sort_keys=True, default=str)[:4000]}"
        f"\n--- rust\n{json.dumps(rs, indent=1, sort_keys=True, default=str)[:4000]}"
    )


def snapshot(db: str, tables: Iterable[str], ignore_columns: Iterable[str] = ()) -> dict:
    """Full contents of ``tables`` (schema-qualified), rows sorted, volatile columns masked."""
    masked = set(ignore_columns)
    out = {}
    for table in tables:
        raw = pgcluster.psql(
            f"SELECT coalesce(json_agg(row_to_json(t)), '[]') FROM {table} t", db,
        )
        rows = json.loads(raw)
        for row in rows:
            for col in list(row):
                if col in masked or f"{table}.{col}" in masked:
                    row[col] = "<masked>"
        out[table] = sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, default=str))
    return out


class Pair:
    """Runs one logical request against both backends."""

    def __init__(self, py_app, rust_base: str, *, run_db: str, seed_db: str):
        self.py_app = py_app
        self.rust = httpx.Client(base_url=rust_base, timeout=30)
        self.run_db = run_db
        self.seed_db = seed_db
        self.loop = asyncio.new_event_loop()

    def close(self) -> None:
        from app.database import engine, read_engine

        self.loop.run_until_complete(engine.dispose())
        self.loop.run_until_complete(read_engine.dispose())
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.close()
        self.rust.close()

    # -- database isolation ------------------------------------------------
    def reset(self) -> None:
        from app.database import engine, read_engine

        self.loop.run_until_complete(engine.dispose())
        self.loop.run_until_complete(read_engine.dispose())
        pgcluster.clone(self.run_db, self.seed_db)

    # -- transport ------------------------------------------------------------
    async def _py(self, method, path, **kw) -> Side:
        # raise_app_exceptions=False: see the 500 a real client gets.
        transport = httpx.ASGITransport(app=self.py_app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://parity") as c:
            r = await c.request(method, path, **kw)
            return Side(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content)

    def _rs(self, method, path, **kw) -> Side:
        r = self.rust.request(method, path, **kw)
        return Side(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content)

    def call(
        self,
        method: str,
        path: str,
        *,
        token: Optional[str] = None,
        json_body: Any = MISSING,
        params: Optional[dict] = None,
        headers: Optional[dict] = None,
        tables: Iterable[str] = (),
        ignore: Iterable[str] = (),
        unordered: Iterable[str] = (),
        ignore_columns: Iterable[str] = (),
    ) -> Result:
        """Same request to both backends, each on a fresh seeded database.

        ``tables``: schema-qualified tables whose post-request contents must
        match (use for writes). ``ignore``: dotted JSON paths whose values are
        legitimately non-deterministic (timestamps of "now", random ids).
        """
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        kw: dict = {"headers": hdrs, "params": params}
        if json_body is not MISSING:
            kw["json"] = json_body
        tables = list(tables)

        self.reset()
        py = self.loop.run_until_complete(self._py(method, path, **kw))
        py_db = snapshot(self.run_db, tables, ignore_columns) if tables else None

        self.reset()
        rs = self._rs(method, path, **kw)
        rs_db = snapshot(self.run_db, tables, ignore_columns) if tables else None

        return Result(py, rs, py_db, rs_db, set(ignore), frozenset(unordered))
