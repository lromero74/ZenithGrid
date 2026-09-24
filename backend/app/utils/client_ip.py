"""
Single authoritative client-IP resolver.

Every IP-keyed control (auth rate limits, the public endpoint limiter,
intrusion logging that feeds fail2ban) keys on this value, so it must never
come from a header the client can write.

Resolution order:
1. ``CF-Connecting-IP`` — production ingress is Cloudflare, which overwrites
   this header on every request, so a client cannot forge it through the edge.
2. The RIGHTMOST ``X-Forwarded-For`` entry — proxies append the peer they saw,
   so the last hop was written by the nearest proxy. The leftmost entry is
   whatever the client sent and is never trusted.
3. The socket peer address.

The socket peer alone is not enough: the Cloudflare tunnel reaches uvicorn over
``::1``, which uvicorn's proxy-header middleware does not trust by default, so
every visitor would collapse into one bucket.
"""

from typing import Optional

from starlette.requests import Request

_UNKNOWN = "unknown"


def resolve_client_ip(
    cf_connecting_ip: Optional[str],
    x_forwarded_for: Optional[str],
    peer_host: Optional[str],
) -> str:
    """Pick the client IP from already-extracted header values and the peer."""
    if cf_connecting_ip and cf_connecting_ip.strip():
        return cf_connecting_ip.strip()
    if x_forwarded_for:
        hops = [hop.strip() for hop in x_forwarded_for.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    return peer_host or _UNKNOWN


def client_ip_from_scope(scope: dict) -> str:
    """Resolve the client IP from a raw ASGI scope (for ASGI middleware)."""
    cf_ip = None
    forwarded = []
    for name, value in scope.get("headers", []):
        if name == b"cf-connecting-ip":
            cf_ip = value.decode("latin-1")
        elif name == b"x-forwarded-for":
            forwarded.append(value.decode("latin-1"))
    client = scope.get("client")
    return resolve_client_ip(cf_ip, ", ".join(forwarded), client[0] if client else None)


def client_ip_from_request(request: Request) -> str:
    """Resolve the client IP from a Starlette/FastAPI request."""
    return client_ip_from_scope(request.scope)
