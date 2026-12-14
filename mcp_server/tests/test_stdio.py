"""Real stdio transport: spawn `python -m zenithgrid_mcp` and talk MCP to it, with no network use.

stdout is the protocol channel, so this also proves nothing else (logs, banners) is written to it.
Only calls that never reach the app are made (list tools/prompts, get a prompt, invalid arguments).
"""

from __future__ import annotations

import os
import sys

from mcp import Client, StdioServerParameters

ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("ZENITHGRID_")},
    "ZENITHGRID_BASE_URL": "https://zenith.invalid",
    "ZENITHGRID_ACCESS_TOKEN": "tok-never-sent",
}


def params() -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=["-m", "zenithgrid_mcp"], env=ENV)


async def test_real_stdio_server_lists_tools_and_prompts_and_validates_arguments():
    async with Client(params()) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"list_accounts", "get_bot", "list_positions", "get_prices"} <= tools
        assert all(name.startswith(("get_", "list_")) for name in tools)

        prompts = {p.name for p in (await client.list_prompts()).prompts}
        assert {"daily_account_report", "risk_check", "explain_bot"} <= prompts

        prompt = await client.get_prompt("explain_bot", {"bot_id": "5"})
        assert "get_bot_stats" in prompt.messages[0].content.text

        bad = await client.call_tool("get_bot", {"bot_id": "not-a-number"})
        assert bad.is_error  # rejected by schema validation before any request is made
