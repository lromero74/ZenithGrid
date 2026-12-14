"""Command line entry point: starts offline, explains itself, fails clearly without credentials."""

from __future__ import annotations

import os
import subprocess
import sys

CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("ZENITHGRID_")}


def run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "zenithgrid_mcp", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={**CLEAN_ENV, **(env or {})},
        stdin=subprocess.DEVNULL,
    )


def test_help_exits_cleanly_and_documents_the_environment():
    result = run("--help")
    assert result.returncode == 0
    for name in ("ZENITHGRID_BASE_URL", "ZENITHGRID_ACCESS_TOKEN", "ZENITHGRID_EMAIL", "ZENITHGRID_PASSWORD"):
        assert name in result.stdout
    assert "read-only" in result.stdout.lower()
    assert "Traceback" not in result.stderr


def test_version():
    result = run("--version")
    assert result.returncode == 0 and "zenithgrid-mcp" in result.stdout


def test_list_tools_works_offline_without_credentials():
    result = run("--list-tools")
    assert result.returncode == 0
    names = result.stdout.split()
    assert "list_accounts" in names and "get_bot" in names
    assert all(n.startswith(("get_", "list_")) for n in names)


def test_missing_credentials_is_a_clear_error_not_a_traceback():
    result = run()
    assert result.returncode == 2
    assert "ZENITHGRID_ACCESS_TOKEN" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""  # stdout is the MCP protocol channel: nothing else may be written to it


def test_http_base_url_for_a_remote_host_is_refused():
    result = run(env={"ZENITHGRID_BASE_URL": "http://example.test", "ZENITHGRID_ACCESS_TOKEN": "t"})
    assert result.returncode == 2
    assert "https" in result.stderr
