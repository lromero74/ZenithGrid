"""Shared test helpers: a fake ZenithGrid app behind httpx.MockTransport.

No test in this package touches the network. Every HTTP call goes to
`FakeApp.handler`, which answers from a script and records what was asked.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from zenithgrid_mcp.cache import TTLCache
from zenithgrid_mcp.client import ReadOnlyClient
from zenithgrid_mcp.config import Config
from zenithgrid_mcp.server import build_server
from zenithgrid_mcp.service import ReadService

BASE_URL = "https://zenith.test"
REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER_PATH = REPO_ROOT / "parity" / "route_ledger.json"


@dataclass
class Resp:
    """One scripted HTTP response."""

    status: int = 200
    json: Any = None
    headers: dict[str, str] | None = None
    text: str | None = None


class FakeApp:
    """Scripted stand-in for the ZenithGrid REST API."""

    def __init__(self) -> None:
        self._script: dict[tuple[str, str], list[Any]] = {}
        self.requests: list[httpx.Request] = []
        self.unscripted: list[tuple[str, str]] = []
        self.sleeps: list[float] = []
        # Default identity so token-only configs can resolve a user key.
        self.on("GET", "/api/auth/me", Resp(json={"id": 7, "email": "louis@example.test"}))

    def on(self, method: str, path: str, *items: Any) -> None:
        """Script responses for (method, path). Items are Resp, an Exception to raise, or a callable(request)."""
        self._script[(method.upper(), path)] = list(items)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        items = self._script.get(key)
        if not items:
            self.unscripted.append(key)
            return httpx.Response(501, json={"detail": "unscripted fake route"})
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(request)
        if item.text is not None:
            return httpx.Response(item.status, text=item.text, headers=item.headers)
        return httpx.Response(item.status, json=item.json, headers=item.headers)

    def calls(self, method: str | None = None, path: str | None = None) -> list[httpx.Request]:
        return [
            r
            for r in self.requests
            if (method is None or r.method == method.upper()) and (path is None or r.url.path == path)
        ]

    def query(self, request: httpx.Request) -> dict[str, str]:
        return dict(request.url.params)


@pytest.fixture
def fake() -> FakeApp:
    app = FakeApp()
    yield app
    assert not app.unscripted, f"unscripted requests reached the fake app: {app.unscripted}"


def make_config(**overrides: Any) -> Config:
    values: dict[str, Any] = {"base_url": BASE_URL, "access_token": "tok-access-AAAA"}
    values.update(overrides)
    return Config(**values)


@pytest.fixture
def config_factory() -> Callable[..., Config]:
    return make_config


@pytest.fixture
async def client(fake: FakeApp):
    c = ReadOnlyClient(make_config(), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    yield c
    await c.aclose()


@pytest.fixture
async def client_factory(fake: FakeApp):
    """Build clients (all closed at teardown) against the shared fake app."""
    made: list[ReadOnlyClient] = []

    def factory(**overrides: Any) -> ReadOnlyClient:
        c = ReadOnlyClient(make_config(**overrides), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
        made.append(c)
        return c

    yield factory
    for c in made:
        await c.aclose()


@pytest.fixture
async def service(fake: FakeApp, client: ReadOnlyClient):
    return ReadService(client, TTLCache(ttl_seconds=25), max_chars=60_000, max_items=100)


@pytest.fixture
async def built(fake: FakeApp):
    """A fully assembled MCP server wired to the fake app (no network)."""
    c = ReadOnlyClient(make_config(), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    server = build_server(make_config(), client=c)
    yield server
    await c.aclose()


def load_ledger() -> list[dict[str, Any]]:
    with LEDGER_PATH.open() as handle:
        return json.load(handle)["routes"]
