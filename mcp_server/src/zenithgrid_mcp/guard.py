"""The one read-only choke point. Every outbound request is checked here, before it is built."""

from __future__ import annotations

from .errors import ReadOnlyViolation
from .routes import AUTH_POST_ROUTES, READ_ROUTES


def assert_read_only(method: str, route: str, *, auth: bool = False) -> None:
    """Allow only GET on READ_ROUTES, or POST on the login/refresh routes when `auth` is set by the client itself."""
    if method == "GET" and not auth:
        if route in READ_ROUTES:
            return
        raise ReadOnlyViolation(f"GET {route!r} is not on the read-only allowlist")
    if auth and method == "POST" and route in AUTH_POST_ROUTES:
        return
    raise ReadOnlyViolation(f"{method} {route!r} is refused: this server is read-only")
