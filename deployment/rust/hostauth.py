"""Host-side helpers for prod checks (stdlib only; runs ON fedora).

Mints a short-lived access token for a smoke user by reading JWT_SECRET_KEY
from prod's own backend/.env. The secret and the token never leave the host
and are never printed.
"""

import base64
import hashlib
import hmac
import json
import os
import time
import uuid

ENV_FILE = os.path.expanduser("~/ZenithGrid/backend/.env")


def _env_value(key: str):
    for line in open(ENV_FILE):
        line = line.strip()
        if line.startswith(f"{key}="):
            v = line.split("=", 1)[1].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return v
    return None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def mint_access_token(user_id: int, ttl_seconds: int = 1800) -> str:
    secret = _env_value("JWT_SECRET_KEY")
    if not secret:
        raise SystemExit("JWT_SECRET_KEY not found in backend/.env")
    now = int(time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps({
        "sub": str(user_id), "email": "rust-smoke@localhost", "type": "access",
        "jti": f"rust-smoke-{uuid.uuid4()}", "iat": now, "exp": now + ttl_seconds,
    }, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(sig)}"
