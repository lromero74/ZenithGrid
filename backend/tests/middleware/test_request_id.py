"""Tests for backend/app/middleware/request_id.py (P2b logging slice 1).


The incoming X-Request-ID header is untrusted: only [A-Za-z0-9._-]{1,64} is
accepted, everything else is replaced with a generated UUID (never logging
the raw value). The response echoes the FINAL id. The middleware is pure
ASGI (no body reads, no header logging) so WebSocket/streaming pass through.
"""

import asyncio
import logging
import re

import httpx
import pytest
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from app.logging_config import get_trace_id
from app.middleware.request_id import RequestIdMiddleware

_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SECRET = "Bearer super-secret-token-abc123"


def _build_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)

    @app.get("/trace")
    async def _trace(request: Request):
        return {"trace_id": get_trace_id(), "scope_id": request.scope.get("request_id")}

    @app.post("/echo-body")
    async def _echo_body(request: Request):
        body = await request.body()
        return {"trace_id": get_trace_id(), "body": body.decode()}

    @app.websocket("/ws")
    async def _ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json({"trace_id": get_trace_id()})
        await websocket.close()

    return app


@pytest.fixture()
def client():
    return TestClient(_build_app())


class TestValidRequestId:
    def test_valid_id_kept_and_echoed(self, client):
        resp = client.get("/trace", headers={"X-Request-ID": "good-id_1.2"})
        assert resp.status_code == 200
        assert resp.json() == {"trace_id": "good-id_1.2", "scope_id": "good-id_1.2"}
        assert resp.headers["X-Request-ID"] == "good-id_1.2"

    def test_missing_id_generates_valid_id(self, client):
        resp = client.get("/trace")
        assert resp.status_code == 200
        generated = resp.headers["X-Request-ID"]
        assert _VALID_ID.match(generated)
        assert resp.json()["trace_id"] == generated


class TestUntrustedRequestId:
    @pytest.mark.parametrize("raw", [
        "evil\ninjected: true",
        "evil\rinjected",
        "\x1b[31mred",
        "x" * 65,  # overlong
        "tëst-unicode",
        '{"forged": true}',
        "../../escape",
        "semi;colon",
    ])
    def test_malicious_id_replaced_and_final_echoed(self, client, caplog, raw):
        # Send as latin-1 bytes: that is what the wire carries (HTTP headers
        # are latin-1); httpx refuses non-ASCII str headers client-side.
        with caplog.at_level(logging.DEBUG):
            resp = client.get("/trace", headers=[(b"X-Request-ID", raw.encode("latin-1"))])
        assert resp.status_code == 200
        final = resp.headers["X-Request-ID"]
        assert _VALID_ID.match(final), f"echoed id must be the sanitized id, got {final!r}"
        assert final != raw
        assert resp.json()["trace_id"] == final
        # Never log the raw header value.
        for record in caplog.records:
            assert raw not in record.getMessage()

    def test_secret_headers_never_logged(self, client, caplog):
        with caplog.at_level(logging.DEBUG):
            resp = client.post(
                "/echo-body",
                headers={"Authorization": _SECRET, "Cookie": "session=abc-secret"},
                content='{"user": "louis"}',
            )
        assert resp.status_code == 200
        assert resp.json()["body"] == '{"user": "louis"}'  # body passes through untouched
        for record in caplog.records:
            rendered = record.getMessage()
            assert _SECRET not in rendered
            assert "abc-secret" not in rendered


class TestIsolation:
    def test_concurrent_requests_do_not_cross_contaminate(self):
        app = _build_app()
        transport = httpx.ASGITransport(app=app)

        async def _run():
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                async def _get(rid):
                    r = await c.get("/trace", headers={"X-Request-ID": rid})
                    return r.json()["trace_id"]

                return await asyncio.gather(_get("req-AAA"), _get("req-BBB"))

        first, second = asyncio.run(_run())
        assert (first, second) == ("req-AAA", "req-BBB")


class TestStreamingPassthrough:
    def test_websocket_route_still_works(self, client):
        with client.websocket_connect("/ws") as ws:
            data = ws.receive_json()
        assert _VALID_ID.match(data["trace_id"])
