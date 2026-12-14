"""Redaction of everything a tool returns. Security-critical: nothing secret-like may reach the model.

Two layers:

1. KEYS. Any dict key (any depth, any case, any separator style) containing one of
   SECRET_KEY_FRAGMENTS has its value replaced wholesale, whatever its type, so long
   hex/base64 blobs, nested objects and lists under such keys can never survive.
   Booleans and null are kept: they cannot hold a secret and "has_api_key: true" is useful.
2. VALUES. Free text under harmless keys is scanned for unmistakable secret formats
   (PEM private keys, JWTs, Bearer values, app API keys, URL credentials, key-looking URL
   segments and secret query parameters). Everything else (numbers, ticker symbols,
   transaction hashes, ordinary prose) is left alone so reports stay useful.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"
TOO_DEEP = "[too deep]"
MAX_DEPTH = 40

# Spec list first, then names this app actually uses (keyed RPC URLs, cookies, TOTP, one-time codes).
SECRET_KEY_FRAGMENTS: frozenset[str] = frozenset(
    {
        "secret",
        "private_key",
        "privatekey",
        "api_key",
        "apikey",
        "token",
        "password",
        "passphrase",
        "mnemonic",
        "seed",
        "webhook",
        "authorization",
        "jwt",
        "session",
        "credential",
        "signing",
        # additions
        "rpc_url",
        "rpcurl",
        "cookie",
        "bearer",
        "totp",
        "passwd",
        "verification_code",
        "backup_code",
        "recovery_code",
    }
)


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


_NORMALISED_FRAGMENTS = tuple(sorted({_normalise(f) for f in SECRET_KEY_FRAGMENTS}))
_NAME_KEYS = ("key", "name", "setting", "setting_key", "field")


def is_secret_key(key: Any) -> bool:
    normalised = _normalise(str(key))
    return any(fragment in normalised for fragment in _NORMALISED_FRAGMENTS)


_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_APP_KEY = re.compile(r"\bzgk_[A-Za-z0-9_-]{8,}")
_URL_USERINFO = re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")
_SECRET_QUERY = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|key|token|access[_-]?token|secret|signature|sig|auth|password)=)[^&\s#]+"
)
_URL = re.compile(r"https?://[^\s\"'<>]+")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_KEYLIKE = re.compile(r"^[A-Za-z0-9_-]{24,}$")


def _looks_like_key_segment(segment: str) -> bool:
    """A long, slug-unlike token (digits, at most one hyphen) or a UUID: typical of keys embedded in URLs."""
    if _UUID.match(segment):
        return True
    return bool(_KEYLIKE.match(segment)) and any(c.isdigit() for c in segment) and segment.count("-") <= 1


def _scrub_url(match: re.Match) -> str:
    url = match.group(0)
    head, sep, tail = url.partition("?")
    pieces = head.split("/")
    # pieces[0:3] are "https:", "", "host"; the rest are path segments.
    for i in range(3, len(pieces)):
        if _looks_like_key_segment(pieces[i]):
            pieces[i] = REDACTED
    return "/".join(pieces) + sep + tail


def _scrub_string(text: str) -> str:
    if len(text) < 8:
        return text
    text = _PEM.sub(REDACTED, text)
    text = _JWT.sub(REDACTED, text)
    text = _BEARER.sub("Bearer " + REDACTED, text)
    text = _APP_KEY.sub(REDACTED, text)
    text = _URL_USERINFO.sub(REDACTED, text)
    text = _URL.sub(_scrub_url, text)
    text = _SECRET_QUERY.sub(r"\1" + REDACTED, text)
    return text


def _is_secret_row(row: dict) -> bool:
    """{"key": "coinbase_api_secret", "value": "..."} style rows: the NAME is secret-like, so the value is too."""
    return "value" in row and any(isinstance(row.get(n), str) and is_secret_key(row[n]) for n in _NAME_KEYS)


def redact(value: Any, _depth: int = 0) -> Any:
    """Return a redacted deep copy of JSON-like data. The input is never modified."""
    if _depth > MAX_DEPTH:
        return TOO_DEEP
    if isinstance(value, dict):
        secret_row = _is_secret_row(value)
        out: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if is_secret_key(key) or (secret_row and key == "value"):
                out[key] = item if (item is None or isinstance(item, bool)) else REDACTED
            else:
                out[key] = redact(item, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item, _depth + 1) for item in value]
    if isinstance(value, str):
        return _scrub_string(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _scrub_string(str(value))
