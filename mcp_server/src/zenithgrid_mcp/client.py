"""HTTP client for the ZenithGrid REST API. READ-ONLY by construction.

* The only public request method is `request()`/`get()`, and `request()` accepts GET only.
* All traffic funnels through `_transmit()`, which calls `guard.assert_read_only()` first.
* The only POSTs are login and refresh, issued by this class itself (never through the public path).
* Redirects are never followed; response bodies never appear in errors; tokens are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import quote

import httpx

from . import __version__, routes
from .config import Config
from .errors import SafeToolError
from .guard import assert_read_only

_PATH_STR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_QUERY_KEY = re.compile(r"^[a-z][a-z_]{0,39}$")
# No spaces, quotes, pipes, ampersands, backticks, braces, slashes: the app's intrusion detection scans
# query strings and can ban the caller's IP on injection-shaped text, so we never send any.
_QUERY_STR = re.compile(r"^[A-Za-z0-9_.:,+-]{0,1200}$")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
MAX_ID = 1_000_000_000
MAX_RETRY_AFTER = 30.0
DEFAULT_RETRY_AFTER = 1.0

MFA_MESSAGE = (
    "This account has multi-factor authentication enabled, which this server cannot complete "
    "non-interactively (it never stores TOTP secrets). Options: set ZENITHGRID_ACCESS_TOKEN "
    "(and ZENITHGRID_REFRESH_TOKEN) from a browser session where you already completed MFA, "
    "or ZENITHGRID_DEVICE_TRUST_TOKEN if you chose 'remember this device'. "
    "Scoped API keys (Phase 2 of the MCP plan) will remove this limitation."
)

Sleep = Callable[[float], Awaitable[None]]


@dataclass
class _Reply:
    status: int
    headers: httpx.Headers
    body: bytes


def fill_path(route: str, path: Mapping[str, Any] | None) -> str:
    """Substitute and validate path parameters: positive ints or short safe slugs, nothing else."""
    wanted = set(_PLACEHOLDER.findall(route))
    given = dict(path or {})
    if set(given) != wanted:
        raise SafeToolError("invalid_request", "Invalid path parameters for this request.")
    values: dict[str, str] = {}
    for name, value in given.items():
        if type(value) is int and 1 <= value <= MAX_ID:
            values[name] = str(value)
        elif isinstance(value, str) and _PATH_STR.fullmatch(value):
            values[name] = quote(value, safe="")
        else:
            raise SafeToolError("invalid_request", f"Invalid value for path parameter {name!r}.")
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], route)


def clean_query(query: Mapping[str, Any] | None) -> dict[str, str]:
    """Drop nulls, encode bools/ints, and refuse any string with unexpected characters."""
    cleaned: dict[str, str] = {}
    for key, value in (query or {}).items():
        if not _QUERY_KEY.fullmatch(str(key)):
            raise SafeToolError("invalid_request", "Invalid query parameter name.")
        if value is None:
            continue
        if isinstance(value, bool):
            cleaned[key] = "true" if value else "false"
        elif isinstance(value, int):
            cleaned[key] = str(value)
        elif isinstance(value, str) and _QUERY_STR.fullmatch(value):
            cleaned[key] = value
        else:
            raise SafeToolError("invalid_request", f"Invalid value for query parameter {key!r}.")
    return cleaned


def _retry_after(headers: httpx.Headers) -> float:
    raw = headers.get("retry-after")
    try:
        seconds = float(raw) if raw is not None else DEFAULT_RETRY_AFTER
    except ValueError:
        return DEFAULT_RETRY_AFTER
    return min(MAX_RETRY_AFTER, max(0.0, seconds))


class ReadOnlyClient:
    """Authenticated, GET-only client. One instance == one user."""

    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._config = config
        self._sleep = sleep
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            transport=transport,
            timeout=config.timeout_seconds,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": f"zenithgrid-mcp/{__version__}"},
        )
        self._access: str | None = config.access_token
        self._refresh: str | None = config.refresh_token
        self._user_key: str | None = None
        self._auth_lock = asyncio.Lock()

    def __repr__(self) -> str:  # never include tokens
        return f"ReadOnlyClient(base_url={self._config.base_url!r})"

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ public read API

    async def get(
        self, route: str, *, path: Mapping[str, Any] | None = None, query: Mapping[str, Any] | None = None
    ) -> Any:
        return await self.request("GET", route, path=path, query=query)

    async def request(
        self,
        method: str,
        route: str,
        *,
        path: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
    ) -> Any:
        """Send a read request. Anything but a GET of an allowlisted route raises ReadOnlyViolation first.

        `method` exists so the refusal of other verbs is explicit and testable; once the guard has passed it is
        always GET, and the transport layer re-checks (see `_transmit`).
        """
        assert_read_only(method, route)
        url_path = fill_path(route, path)
        params = clean_query(query)
        token = await self._ensure_token()
        reply = await self._send_get(route, url_path, params, token)
        if reply.status == 401:
            await self._reauthenticate(failed_token=token)
            token = self._access
            reply = await self._send_get(route, url_path, params, token)
            if reply.status == 401:
                raise SafeToolError(
                    "unauthorized", "The app rejected the credentials (unauthorized) even after re-authenticating."
                )
        return self._parse_json(reply)

    async def user_key(self) -> str:
        """Stable id of the authenticated user, used to partition the cache. Never the token itself."""
        if self._user_key is None:
            await self._ensure_token()  # a login/refresh response already names the user
        if self._user_key is None:
            data = await self.get(routes.AUTH_ME)
            user_id = data.get("id") if isinstance(data, dict) else None
            if isinstance(user_id, int) and not isinstance(user_id, bool):
                self._user_key = str(user_id)
            else:
                digest = hashlib.sha256((self._access or "").encode()).hexdigest()[:12]
                self._user_key = f"token:{digest}"
        return self._user_key

    # ------------------------------------------------------------------ transport (single choke point)

    async def _transmit(
        self,
        method: str,
        route: str,
        url_path: str,
        *,
        params: Mapping[str, str] | None = None,
        token: str | None = None,
        json_body: Any = None,
        auth: bool = False,
    ) -> _Reply:
        assert_read_only(method, route, auth=auth)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with self._http.stream(
                method, url_path, params=params or None, headers=headers, json=json_body
            ) as response:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self._config.max_response_bytes:
                        raise SafeToolError("too_large", "The app's response was too large to read safely.")
                    chunks.append(chunk)
                return _Reply(response.status_code, response.headers, b"".join(chunks))
        except httpx.TimeoutException:
            raise SafeToolError(
                "timeout", f"The request to the app timed out after {self._config.timeout_seconds:g}s."
            ) from None
        except httpx.TransportError:
            raise SafeToolError(
                "connection",
                "Could not connect to the app (network error); check ZENITHGRID_BASE_URL and connectivity.",
            ) from None
        except httpx.HTTPError:
            raise SafeToolError("bad_response", "The app's response could not be read.") from None

    async def _send_get(self, route: str, url_path: str, params: Mapping[str, str], token: str | None) -> _Reply:
        reply = await self._transmit("GET", route, url_path, params=params, token=token)
        if reply.status == 429:
            await self._sleep(_retry_after(reply.headers))
            reply = await self._transmit("GET", route, url_path, params=params, token=token)
            if reply.status == 429:
                raise SafeToolError(
                    "rate_limited", "The app is rate limited right now; wait a minute and try again with fewer calls."
                )
        if reply.status != 401:
            self._raise_for_status(reply)
        return reply

    @staticmethod
    def _raise_for_status(reply: _Reply) -> None:
        status = reply.status
        if 200 <= status < 300:
            return
        if 300 <= status < 400:
            raise SafeToolError(
                "redirect", f"The app answered with an unexpected redirect (HTTP {status}); not followed."
            )
        if status in (400, 422):
            raise SafeToolError(
                "invalid_request", f"The app rejected the request (HTTP {status}); check the arguments."
            )
        if status == 401:
            raise SafeToolError("unauthorized", "Not authenticated (unauthorized).")
        if status == 403:
            raise SafeToolError(
                "forbidden",
                "This user is not permitted to read that (HTTP 403); some routes are superuser-only.",
            )
        if status == 404:
            raise SafeToolError("not_found", "That item was not found (or is not visible to this user).")
        if status == 429:
            raise SafeToolError("rate_limited", "The app is rate limited right now.")
        if status >= 500:
            raise SafeToolError("server_error", f"The app reported a server error (HTTP {status}); try again later.")
        raise SafeToolError("http_error", f"The app answered with HTTP {status}.")

    @staticmethod
    def _parse_json(reply: _Reply) -> Any:
        try:
            return json.loads(reply.body)
        except (ValueError, RecursionError):
            raise SafeToolError("bad_response", "The app returned a response that is not valid JSON.") from None

    # ------------------------------------------------------------------ authentication

    async def _ensure_token(self) -> str | None:
        if self._access is None:
            await self._reauthenticate(failed_token=None)
        return self._access

    async def _reauthenticate(self, *, failed_token: str | None) -> None:
        async with self._auth_lock:
            if self._access is not None and self._access != failed_token:
                return  # another task already renewed the token while we waited for the lock
            if self._refresh and await self._try_refresh():
                return
            if self._config.email and self._config.password:
                await self._login()
                return
            raise SafeToolError(
                "unauthorized",
                "The access token was rejected or has expired (unauthorized). Set ZENITHGRID_REFRESH_TOKEN, "
                "or ZENITHGRID_EMAIL and ZENITHGRID_PASSWORD, so the server can re-authenticate.",
            )

    async def _auth_post(self, route: str, body: dict[str, Any]) -> _Reply:
        return await self._transmit("POST", route, route, json_body=body, auth=True)

    def _adopt(self, data: Any) -> bool:
        """Store tokens from a login/refresh response. Returns False if it carries no access token."""
        if not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
            return False
        self._access = data["access_token"]
        refresh = data.get("refresh_token")
        if isinstance(refresh, str) and refresh:
            self._refresh = refresh
        user = data.get("user")
        user_id = user.get("id") if isinstance(user, dict) else None
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            self._user_key = str(user_id)
        return True

    async def _try_refresh(self) -> bool:
        reply = await self._auth_post(routes.AUTH_REFRESH, {"refresh_token": self._refresh})
        if reply.status == 429:
            raise SafeToolError("rate_limited", "Token refresh is rate limited; wait a few minutes.")
        if reply.status != 200:
            self._refresh = None
            return False
        if not self._adopt(self._parse_json(reply)):
            self._refresh = None
            return False
        return True

    async def _login(self) -> None:
        body: dict[str, Any] = {"email": self._config.email, "password": self._config.password}
        if self._config.device_trust_token:
            body["device_trust_token"] = self._config.device_trust_token
        reply = await self._auth_post(routes.AUTH_LOGIN, body)
        if reply.status == 429:
            raise SafeToolError("rate_limited", "Login is rate limited; wait a few minutes before retrying.")
        if reply.status in (400, 401, 403, 422):
            raise SafeToolError(
                "login_failed",
                "Login was rejected: check ZENITHGRID_EMAIL / ZENITHGRID_PASSWORD and that the account is active.",
            )
        self._raise_for_status(reply)
        data = self._parse_json(reply)
        if isinstance(data, dict) and data.get("mfa_required"):
            raise SafeToolError("mfa_required", MFA_MESSAGE)
        if not self._adopt(data):
            raise SafeToolError("bad_response", "The login response did not contain an access token.")
