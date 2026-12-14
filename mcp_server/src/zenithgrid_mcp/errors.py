"""Errors. Messages are written for the model and the user: short, safe, never a response body."""

from __future__ import annotations

from mcp.server.mcpserver.exceptions import ToolError


class ReadOnlyViolation(Exception):
    """Raised BEFORE any request when something tries to leave the read-only allowlist.

    This is a programming error (or an attack), never an expected condition, so it is
    deliberately not a ToolError: the MCP layer reports it to the model as a generic crash.
    """


class SafeToolError(ToolError):
    """A failure whose message is safe to show the model: no bodies, headers, tokens or URLs with secrets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
