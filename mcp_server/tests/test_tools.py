"""Every tool: happy path through the real MCP server, with the exact upstream request checked."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from mcp import Client

from conftest import Resp, load_ledger
from zenithgrid_mcp import routes


@dataclass
class Case:
    tool: str
    args: dict[str, Any]
    route: str  # route template the tool must declare
    path: str  # concrete path that must be requested
    query: dict[str, str] = field(default_factory=dict)
    response: Any = field(default_factory=lambda: {"ok": True})


CASES = [
    Case(
        "list_accounts",
        {},
        routes.ACCOUNTS,
        "/api/accounts",
        {"include_inactive": "false"},
        [{"id": 1, "name": "Paper"}],
    ),
    Case("list_accounts", {"include_inactive": True}, routes.ACCOUNTS, "/api/accounts", {"include_inactive": "true"}),
    Case("get_account", {"account_id": 3}, routes.ACCOUNT, "/api/accounts/3"),
    Case(
        "get_account_portfolio",
        {"account_id": 3},
        routes.ACCOUNT_PORTFOLIO,
        "/api/accounts/3/portfolio",
        {"include_details": "true"},
    ),
    Case(
        "get_account_portfolio",
        {"account_id": 3, "include_details": False},
        routes.ACCOUNT_PORTFOLIO,
        "/api/accounts/3/portfolio",
        {"include_details": "false"},
    ),
    Case("get_account_balances", {}, routes.ACCOUNT_BALANCES, "/api/account/balances"),
    Case(
        "get_account_balances", {"account_id": 2}, routes.ACCOUNT_BALANCES, "/api/account/balances", {"account_id": "2"}
    ),
    Case(
        "get_aggregate_value",
        {"account_id": 2},
        routes.ACCOUNT_AGGREGATE_VALUE,
        "/api/account/aggregate-value",
        {"account_id": "2"},
    ),
    Case(
        "get_account_value_history",
        {},
        routes.ACCOUNT_VALUE_HISTORY,
        "/api/account-value/history",
        {"days": "30", "include_paper_trading": "false"},
    ),
    Case(
        "get_account_value_history",
        {"days": 90, "account_id": 4, "include_paper_trading": True},
        routes.ACCOUNT_VALUE_HISTORY,
        "/api/account-value/history",
        {"days": "90", "account_id": "4", "include_paper_trading": "true"},
    ),
    Case("list_positions", {}, routes.POSITIONS, "/api/positions/", {"limit": "50", "offset": "0"}),
    Case(
        "list_positions",
        {"status": "closed", "account_id": 3, "limit": 10, "offset": 20},
        routes.POSITIONS,
        "/api/positions/",
        {"status": "closed", "account_id": "3", "limit": "10", "offset": "20"},
    ),
    Case("get_position", {"position_id": 77}, routes.POSITION, "/api/positions/77"),
    Case(
        "get_position_trades",
        {"position_id": 77},
        routes.POSITION_TRADES,
        "/api/positions/77/trades",
        {},
        [{"id": 1, "side": "buy"}],
    ),
    Case(
        "get_positions_summary",
        {"account_id": 3},
        routes.POSITIONS_PAGE_SUMMARY,
        "/api/positions/page-summary",
        {"account_id": "3"},
    ),
    Case("get_realized_pnl", {}, routes.POSITIONS_REALIZED_PNL, "/api/positions/realized-pnl", {"by_pair": "false"}),
    Case(
        "get_realized_pnl",
        {"account_id": 3, "by_pair": True},
        routes.POSITIONS_REALIZED_PNL,
        "/api/positions/realized-pnl",
        {"account_id": "3", "by_pair": "true"},
    ),
    Case(
        "get_completed_trade_stats",
        {"account_id": 3},
        routes.POSITIONS_COMPLETED_STATS,
        "/api/positions/completed/stats",
        {"account_id": "3"},
    ),
    Case("list_bots", {}, routes.BOTS, "/api/bots/", {"active_only": "false"}),
    Case(
        "list_bots",
        {"active_only": True, "account_id": 3},
        routes.BOTS,
        "/api/bots/",
        {"active_only": "true", "account_id": "3"},
    ),
    Case("get_bot", {"bot_id": 5}, routes.BOT, "/api/bots/5"),
    Case("get_bot_stats", {"bot_id": 5}, routes.BOT_STATS, "/api/bots/5/stats"),
    Case(
        "get_bot_decision_logs",
        {"bot_id": 5},
        routes.BOT_DECISION_LOGS,
        "/api/bots/5/decision-logs",
        {"limit": "25", "offset": "0"},
    ),
    Case(
        "get_bot_decision_logs",
        {"bot_id": 5, "limit": 10, "offset": 5, "product_id": "ETH-USD", "since": "2026-12-01T00:00:00"},
        routes.BOT_DECISION_LOGS,
        "/api/bots/5/decision-logs",
        {"limit": "10", "offset": "5", "product_id": "ETH-USD", "since": "2026-12-01T00:00:00"},
    ),
    Case("get_bot_sync_preview", {"bot_id": 5}, routes.BOT_SYNC_PREVIEW, "/api/bots/5/sync-preview", {"scope": "all"}),
    Case(
        "get_bot_sync_preview",
        {"bot_id": 5, "target_bot_id": 6, "scope": "definition"},
        routes.BOT_SYNC_PREVIEW,
        "/api/bots/5/sync-preview",
        {"target_bot_id": "6", "scope": "definition"},
    ),
    Case("list_report_goals", {}, routes.REPORTS_GOALS, "/api/reports/goals"),
    Case("list_report_goals", {"account_id": 3}, routes.REPORTS_GOALS, "/api/reports/goals", {"account_id": "3"}),
    Case(
        "list_report_schedules",
        {"account_id": 3},
        routes.REPORTS_SCHEDULES,
        "/api/reports/schedules",
        {"account_id": "3"},
    ),
    Case("list_reports", {}, routes.REPORTS_HISTORY, "/api/reports/history", {"limit": "10", "offset": "0"}),
    Case(
        "list_reports",
        {"limit": 5, "offset": 5, "account_id": 3, "schedule_id": 2},
        routes.REPORTS_HISTORY,
        "/api/reports/history",
        {"limit": "5", "offset": "5", "account_id": "3", "schedule_id": "2"},
    ),
    Case("get_settings", {}, routes.SETTINGS, "/api/settings"),
    Case("get_health", {}, routes.HEALTH, "/api/health", {}, {"status": "ok", "version": "v5.0.0"}),
    Case("get_stream_health", {}, routes.MARKET_STREAM_HEALTH, "/api/market-stream/health"),
    Case("get_stream_warmup", {}, routes.MARKET_STREAM_WARMUP, "/api/market-stream/warmup"),
    Case(
        "get_prices",
        {"products": ["BTC-USD", "ETH-USD"]},
        routes.PRICES_BATCH,
        "/api/prices/batch",
        {"products": "BTC-USD,ETH-USD"},
        {"BTC-USD": 100000.5, "ETH-USD": 3500.25},
    ),
]

ALL_TOOLS = {case.tool for case in CASES}


async def call(built, name: str, args: dict[str, Any]):
    async with Client(built.mcp) as mcp_client:
        return await mcp_client.call_tool(name, args)


def payload(result) -> dict[str, Any]:
    assert not result.is_error, [getattr(c, "text", c) for c in result.content]
    return json.loads(result.content[0].text)


def template_regex(template: str) -> re.Pattern:
    parts = re.split(r"\{[a-z_]+\}", template)
    return re.compile("^" + "[^/]+".join(re.escape(part) for part in parts) + "$")


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.tool}-{sorted(c.args)}")
async def test_tool_happy_path_makes_exactly_one_matching_get(built, fake, case: Case):
    fake.on("GET", case.path, Resp(json=case.response))
    result = await call(built, case.tool, case.args)
    body = payload(result)
    assert body["data"] == case.response
    assert body["source"].split("?")[0] == case.path

    # Exactly one upstream data request, a GET, to the declared route, with exactly the expected query.
    data_requests = [r for r in fake.requests if r.url.path != "/api/auth/me"]
    assert len(data_requests) == 1
    request = data_requests[0]
    assert request.method == "GET"
    assert fake.query(request) == case.query
    assert template_regex(case.route).match(request.url.path), (case.route, request.url.path)
    assert built.tool_routes[case.tool] == case.route
    assert request.content == b""  # no body on a GET


async def test_the_table_covers_every_registered_tool(built):
    assert set(built.tool_routes) == ALL_TOOLS
    assert 15 <= len(ALL_TOOLS) <= 25


async def test_every_tool_route_is_a_get_route_in_the_ledger(built):
    ledger_gets = {r["path"] for r in load_ledger() if r["method"] == "GET"}
    for tool, route in built.tool_routes.items():
        assert route in ledger_gets, f"{tool} -> {route} is not a GET route in parity/route_ledger.json"
        assert route in routes.READ_ROUTES, f"{tool} -> {route} is not in the client's allowlist"


async def test_no_tool_exposes_a_parameter_that_would_force_exchange_traffic(built):
    forbidden = {"force_fresh", "force_refresh", "refresh", "force", "no_cache"}
    async with Client(built.mcp) as mcp_client:
        tools = (await mcp_client.list_tools()).tools
    assert tools
    for tool in tools:
        assert not (set(tool.input_schema.get("properties", {})) & forbidden), tool.name


async def test_get_account_portfolio_never_sends_force_fresh(built, fake):
    fake.on("GET", "/api/accounts/3/portfolio", Resp(json={}))
    await call(built, "get_account_portfolio", {"account_id": 3})
    assert "force_fresh" not in fake.query(fake.calls("GET", "/api/accounts/3/portfolio")[0])


async def test_secrets_in_upstream_data_never_reach_the_model(built, fake):
    fake.on(
        "GET",
        "/api/accounts",
        Resp(
            json=[
                {
                    "id": 1,
                    "name": "Coinbase",
                    "api_key_name": "organizations/o/apiKeys/k",
                    "wallet_private_key": "0x" + "ab" * 32,
                    "rpc_url": "https://rpc.example.test/v2/" + "c" * 32,
                    "settings": {"telegram": {"bot_token": "123:ABC", "chat_id": 5}},
                }
            ]
        ),
    )
    text = (await call(built, "list_accounts", {})).content[0].text
    for needle in ("organizations/o", "ab" * 32, "c" * 32, "123:ABC"):
        assert needle not in text
    assert '"name": "Coinbase"' in text and '"chat_id": 5' in text


@pytest.mark.parametrize(
    "tool, args",
    [
        ("get_bot", {"bot_id": 0}),
        ("get_bot", {"bot_id": -1}),
        ("get_bot", {"bot_id": "1; drop table"}),
        ("get_bot", {}),
        ("get_account", {"account_id": 10**12}),
        ("list_positions", {"status": "deleted"}),
        ("list_positions", {"limit": 5000}),
        ("list_positions", {"limit": 0}),
        ("get_prices", {"products": []}),
        ("get_prices", {"products": ["btc usd"]}),
        ("get_prices", {"products": ["BTC-USD'--"]}),
        ("get_prices", {"products": ["BTC-USD"] * 60}),
        ("get_bot_decision_logs", {"bot_id": 1, "since": "yesterday; rm -rf"}),
        ("get_bot_decision_logs", {"bot_id": 1, "product_id": "../../etc"}),
        ("get_bot_sync_preview", {"bot_id": 1, "scope": "everything"}),
        ("get_account_value_history", {"days": 0}),
        ("get_account_value_history", {"days": 99999}),
        ("get_realized_pnl", {"account_id": "x"}),
        ("not_a_tool", {}),
    ],
)
async def test_invalid_arguments_are_rejected_without_any_upstream_request(built, fake, tool, args):
    result = await call(built, tool, args)
    assert result.is_error
    assert fake.requests == []


@pytest.mark.parametrize(
    "status, phrase",
    [
        (401, "unauthorized"),
        (403, "not permitted"),
        (404, "not found"),
        (422, "rejected"),
        (429, "rate limited"),
        (500, "server error"),
    ],
)
async def test_upstream_failures_become_short_safe_tool_errors(built, fake, status, phrase):
    fake.on("GET", "/api/bots/5", Resp(status=status, json={"detail": "leak: password=hunter2 Bearer tok-access-AAAA"}))
    result = await call(built, "get_bot", {"bot_id": 5})
    assert result.is_error
    text = result.content[0].text
    assert phrase in text.lower()
    assert "hunter2" not in text and "tok-access-AAAA" not in text and "leak:" not in text
    assert len(text) < 500


async def test_timeout_becomes_a_tool_error(built, fake):
    fake.on("GET", "/api/bots/5", httpx.ReadTimeout("slow"))
    result = await call(built, "get_bot", {"bot_id": 5})
    assert result.is_error and "timed out" in result.content[0].text
