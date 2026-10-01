"""X-Request-ID middleware (P2b logging slice 1).

Pure ASGI: O(1) per request (one header scan, no body read), non-HTTP
scopes (WebSocket/streaming) pass through untouched. The incoming header
is untrusted — only [A-Za-z0-9._-]{1,64} is kept, anything else is
replaced with a generated UUID4 and the raw value is never logged. The
response echoes the FINAL id. Binds trace_id for the request scope via
contextvar (propagates across awaits/tasks, reset per request). This
middleware logs nothing: no bodies, no Authorization/cookie headers.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders

from app.logging_config import reset_trace_id, resolve_request_id, set_trace_id


class RequestIdMiddleware:
    """Accept/assign X-Request-ID, echo it, scope trace_id to the request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw: str | None = None
        for name, value in scope.get("headers", []):
            if name.lower() == b"x-request-id":
                raw = value.decode("latin-1")
                break
        final_id = resolve_request_id(raw)
        scope["request_id"] = final_id
        token = set_trace_id(final_id)
        try:

            async def send_with_id(message):
                if message["type"] == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    headers["X-Request-ID"] = final_id
                await send(message)

            await self.app(scope, receive, send_with_id)
        finally:
            reset_trace_id(token)
