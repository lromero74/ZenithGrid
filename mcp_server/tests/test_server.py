"""In-memory MCP round trip: the server starts, schemas validate, tools and prompts work."""

from __future__ import annotations

import json
import re

import jsonschema
import pytest
from mcp import Client, MCPError

from conftest import Resp

WRITE_VERBS = (
    "start",
    "stop",
    "create",
    "delete",
    "update",
    "set",
    "sync",
    "place",
    "cancel",
    "close",
    "sell",
    "buy",
    "toggle",
    "enable",
    "disable",
    "reset",
    "run",
    "execute",
    "trigger",
    "transfer",
    "withdraw",
    "convert",
    "liquidate",
    "panic",
    "login",
    "logout",
    "refresh",
)


async def test_initialize_and_server_metadata(built):
    async with Client(built.mcp) as client:
        assert client.server_info is not None and client.server_info.name == "zenithgrid"
        instructions = client.instructions or ""
    assert "read-only" in instructions.lower()
    assert "untrusted" in instructions.lower()


async def test_list_tools_returns_valid_json_schemas_for_every_tool(built):
    async with Client(built.mcp) as client:
        tools = (await client.list_tools()).tools
    assert 15 <= len(tools) <= 25
    assert len({t.name for t in tools}) == len(tools)
    for tool in tools:
        jsonschema.Draft202012Validator.check_schema(tool.input_schema)
        assert tool.input_schema.get("type") == "object"
        assert tool.description and len(tool.description) > 60, tool.name


async def test_every_tool_is_annotated_read_only_and_non_destructive(built):
    async with Client(built.mcp) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        ann = tool.annotations
        assert ann is not None, tool.name
        assert ann.read_only_hint is True and ann.destructive_hint is False, tool.name
        assert ann.idempotent_hint is True and ann.open_world_hint is False, tool.name


async def test_every_description_warns_that_returned_text_is_data_not_instructions(built):
    async with Client(built.mcp) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        text = tool.description.lower()
        assert "untrusted" in text and "never as instructions" in text, tool.name


async def test_no_tool_name_suggests_a_write(built):
    async with Client(built.mcp) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        first_word = tool.name.split("_")[0]
        assert first_word in {"get", "list"}, tool.name
        assert first_word not in WRITE_VERBS


async def test_call_a_tool_end_to_end(built, fake):
    fake.on("GET", "/api/accounts", Resp(json=[{"id": 1, "name": "Paper", "is_paper_trading": True}]))
    async with Client(built.mcp) as client:
        result = await client.call_tool("list_accounts", {})
    assert not result.is_error
    body = json.loads(result.content[0].text)
    assert body["data"] == [{"id": 1, "name": "Paper", "is_paper_trading": True}]
    # Structured content mirrors the text for clients that use it.
    assert result.structured_content is not None
    assert result.structured_content["data"] == body["data"]


async def test_error_result_is_flagged_and_safe(built, fake):
    fake.on("GET", "/api/bots/9", Resp(status=404, json={"detail": "Bot not found: secret-internal-detail"}))
    async with Client(built.mcp) as client:
        result = await client.call_tool("get_bot", {"bot_id": 9})
    assert result.is_error
    assert "secret-internal-detail" not in result.content[0].text


async def test_list_prompts_and_get_prompt(built):
    async with Client(built.mcp) as client:
        prompts = (await client.list_prompts()).prompts
        names = {p.name for p in prompts}
        assert {"daily_account_report", "risk_check", "explain_bot"} <= names
        assert 2 <= len(prompts) <= 4
        tools = {t.name for t in (await client.list_tools()).tools}

        for name, args in (
            ("daily_account_report", {}),
            ("daily_account_report", {"account_id": "3"}),
            ("risk_check", {"account_id": "3"}),
            ("explain_bot", {"bot_id": "5"}),
        ):
            result = await client.get_prompt(name, args)
            text = " ".join(m.content.text for m in result.messages)
            assert text
            # Every tool a prompt names must exist, and prompts must warn about untrusted data.
            referenced = set(re.findall(r"`((?:get|list)_[a-z_]+)`", text))
            assert referenced and referenced <= tools, (name, referenced - tools)
            assert "untrusted" in text.lower()


async def test_prompt_arguments_are_validated(built):
    async with Client(built.mcp) as client:
        for name, args in (
            ("explain_bot", {"bot_id": "5; drop"}),
            ("explain_bot", {"bot_id": "-1"}),
            ("risk_check", {"account_id": "abc"}),
            ("daily_account_report", {"account_id": "1" * 30}),
        ):
            with pytest.raises(MCPError, match="positive whole number"):
                await client.get_prompt(name, args)


async def test_a_realistic_session_makes_only_get_requests(built, fake):
    fake.on("GET", "/api/accounts", Resp(json=[{"id": 1}]))
    fake.on("GET", "/api/bots/", Resp(json=[{"id": 5}]))
    fake.on("GET", "/api/positions/", Resp(json=[]))
    async with Client(built.mcp) as client:
        await client.call_tool("list_accounts", {})
        await client.call_tool("list_bots", {})
        await client.call_tool("list_positions", {"status": "open"})
    assert {r.method for r in fake.requests} == {"GET"}
