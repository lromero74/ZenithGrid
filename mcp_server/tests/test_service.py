"""ReadService: redaction + cap + cache, keyed per user."""

from __future__ import annotations

import httpx
import pytest

from conftest import FakeApp, Resp, make_config
from zenithgrid_mcp import routes
from zenithgrid_mcp.cache import TTLCache
from zenithgrid_mcp.client import ReadOnlyClient
from zenithgrid_mcp.errors import SafeToolError
from zenithgrid_mcp.redaction import REDACTED
from zenithgrid_mcp.service import ReadService


class Clock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


def make_service(fake: FakeApp, cache: TTLCache, **config) -> tuple[ReadService, ReadOnlyClient]:
    client = ReadOnlyClient(make_config(**config), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    return ReadService(client, cache, max_chars=60_000, max_items=100), client


async def test_result_is_wrapped_redacted_and_labelled(service, fake):
    fake.on("GET", "/api/accounts", Resp(json=[{"id": 1, "name": "Main", "api_key_name": "orgs/x/keys/y"}]))
    result = await service.read(routes.ACCOUNTS)
    assert result["data"] == [{"id": 1, "name": "Main", "api_key_name": REDACTED}]
    assert result["source"] == "/api/accounts"
    assert result["truncated"] is False and result["notes"] == []
    assert "untrusted" in result["notice"].lower() and "instructions" in result["notice"].lower()


async def test_path_and_query_are_part_of_the_source_label(service, fake):
    fake.on("GET", "/api/bots/9/decision-logs", Resp(json=[]))
    result = await service.read(routes.BOT_DECISION_LOGS, path={"bot_id": 9}, query={"limit": 5, "offset": None})
    assert result["source"] == "/api/bots/9/decision-logs?limit=5"


async def test_repeat_call_within_ttl_is_served_from_cache_without_new_traffic(fake):
    clock = Clock()
    service, client = make_service(fake, TTLCache(ttl_seconds=25, clock=clock))
    fake.on("GET", "/api/accounts", Resp(json=[{"id": 1}]), Resp(json=[{"id": 2}]))
    first = await service.read(routes.ACCOUNTS)
    clock.now += 10
    second = await service.read(routes.ACCOUNTS)
    assert first == second
    assert len(fake.calls("GET", "/api/accounts")) == 1
    clock.now += 20  # now past the 25 s TTL
    third = await service.read(routes.ACCOUNTS)
    assert third["data"] == [{"id": 2}]
    assert len(fake.calls("GET", "/api/accounts")) == 2
    await client.aclose()


async def test_different_queries_are_cached_separately(service, fake):
    fake.on("GET", "/api/bots/", Resp(json=[{"id": 1}]))
    await service.read(routes.BOTS, query={"account_id": 1})
    await service.read(routes.BOTS, query={"account_id": 2})
    await service.read(routes.BOTS, query={"account_id": 1})
    assert len(fake.calls("GET", "/api/bots/")) == 2


async def test_errors_are_not_cached(service, fake):
    fake.on("GET", "/api/accounts", Resp(status=500), Resp(json=[{"id": 1}]))
    with pytest.raises(SafeToolError):
        await service.read(routes.ACCOUNTS)
    assert (await service.read(routes.ACCOUNTS))["data"] == [{"id": 1}]


async def test_two_users_never_share_cache_entries(fake):
    shared = TTLCache(ttl_seconds=25, clock=Clock())

    def me(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": 1 if request.headers["authorization"].endswith("tok-u1") else 2})

    def accounts(request: httpx.Request) -> httpx.Response:
        owner = 1 if request.headers["authorization"].endswith("tok-u1") else 2
        return httpx.Response(200, json=[{"id": 100 + owner, "owner": owner}])

    fake.on("GET", "/api/auth/me", me)
    fake.on("GET", "/api/accounts", accounts)
    svc1, c1 = make_service(fake, shared, access_token="tok-u1")
    svc2, c2 = make_service(fake, shared, access_token="tok-u2")

    first = await svc1.read(routes.ACCOUNTS)
    second = await svc2.read(routes.ACCOUNTS)

    assert first["data"] == [{"id": 101, "owner": 1}]
    assert second["data"] == [{"id": 102, "owner": 2}]
    assert len(fake.calls("GET", "/api/accounts")) == 2
    # And each user still gets their own entry back from the cache.
    assert (await svc1.read(routes.ACCOUNTS))["data"][0]["owner"] == 1
    assert (await svc2.read(routes.ACCOUNTS))["data"][0]["owner"] == 2
    assert len(fake.calls("GET", "/api/accounts")) == 2
    await c1.aclose()
    await c2.aclose()


async def test_long_lists_are_truncated_and_flagged(fake):
    client = ReadOnlyClient(make_config(), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    service = ReadService(client, TTLCache(ttl_seconds=25), max_chars=60_000, max_items=20)
    fake.on("GET", "/api/positions/", Resp(json=[{"id": i, "note": "n"} for i in range(500)]))
    result = await service.read(routes.POSITIONS)
    assert result["truncated"] is True
    assert len(result["data"]) <= 20
    assert result["data"][0]["id"] == 0 and result["data"][-1]["id"] == 499
    assert any("omitted" in note for note in result["notes"])
    await client.aclose()


async def test_oversized_text_is_cut_to_the_character_budget(fake):
    client = ReadOnlyClient(make_config(), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    service = ReadService(client, TTLCache(ttl_seconds=25), max_chars=5_000, max_items=100)
    fake.on("GET", "/api/reports/history", Resp(json={"items": [{"id": i, "html": "z" * 3000} for i in range(40)]}))
    result = await service.read(routes.REPORTS_HISTORY)
    import json as _json

    assert len(_json.dumps(result["data"])) <= 5_000
    assert result["truncated"] is True
    await client.aclose()


async def test_whole_result_including_notes_stays_inside_the_budget_even_with_many_nested_lists(fake):
    import json as _json

    client = ReadOnlyClient(make_config(), transport=httpx.MockTransport(fake.handler), sleep=fake.sleep)
    service = ReadService(client, TTLCache(ttl_seconds=25), max_chars=20_000, max_items=10)
    fake.on("GET", "/api/positions/", Resp(json={"rows": [{"id": i, "legs": list(range(300))} for i in range(100)]}))
    result = await service.read(routes.POSITIONS, query={"limit": 200})
    assert len(_json.dumps(result, indent=2)) <= 20_000
    assert 1 <= len(result["notes"]) <= 7
    assert result["truncated"] is True
    await client.aclose()
