"""Configuration from environment variables. Secrets are excluded from repr so they cannot reach logs."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "https://bigtruckincrypto.com"

MIN_CACHE_TTL, MAX_CACHE_TTL = 5, 120
MIN_TIMEOUT, MAX_TIMEOUT = 1.0, 120.0

CREDENTIAL_HELP = (
    "Set ZENITHGRID_ACCESS_TOKEN (a bearer token, optionally with ZENITHGRID_REFRESH_TOKEN), "
    "or ZENITHGRID_EMAIL and ZENITHGRID_PASSWORD."
)


class ConfigError(Exception):
    """The environment does not describe a usable, safe configuration."""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _normalise_base_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"ZENITHGRID_BASE_URL must be an https:// URL with a host (got {url!r}).")
    if parts.username or parts.password:
        raise ConfigError("ZENITHGRID_BASE_URL must not contain credentials.")
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise ConfigError(
            "ZENITHGRID_BASE_URL must use https:// (plain http is allowed only for localhost), "
            "otherwise your bearer token would travel unencrypted."
        )
    return url.strip().rstrip("/")


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_BASE_URL
    access_token: str | None = field(default=None, repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    email: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    device_trust_token: str | None = field(default=None, repr=False)
    timeout_seconds: float = 20.0
    cache_ttl_seconds: int = 25
    max_response_bytes: int = 8_000_000
    max_output_chars: int = 40_000
    max_list_items: int = 100

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        set_(self, "base_url", _normalise_base_url(self.base_url))
        set_(self, "cache_ttl_seconds", int(min(MAX_CACHE_TTL, max(MIN_CACHE_TTL, self.cache_ttl_seconds))))
        set_(self, "timeout_seconds", float(min(MAX_TIMEOUT, max(MIN_TIMEOUT, self.timeout_seconds))))
        if bool(self.email) != bool(self.password):
            missing = "ZENITHGRID_PASSWORD" if self.email else "ZENITHGRID_EMAIL"
            raise ConfigError(f"{missing} is required together with the other half of the email/password pair.")
        if not (self.access_token or self.refresh_token or (self.email and self.password)):
            raise ConfigError(f"No credentials configured. {CREDENTIAL_HELP}")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        def number(name: str, default: float, cast):
            raw = _clean(env.get(name))
            if raw is None:
                return default
            try:
                return cast(raw)
            except ValueError:
                raise ConfigError(f"{name} must be a number (got {raw!r}).") from None

        return cls(
            base_url=_clean(env.get("ZENITHGRID_BASE_URL")) or DEFAULT_BASE_URL,
            access_token=_clean(env.get("ZENITHGRID_ACCESS_TOKEN")),
            refresh_token=_clean(env.get("ZENITHGRID_REFRESH_TOKEN")),
            email=_clean(env.get("ZENITHGRID_EMAIL")),
            password=_clean(env.get("ZENITHGRID_PASSWORD")),
            device_trust_token=_clean(env.get("ZENITHGRID_DEVICE_TRUST_TOKEN")),
            timeout_seconds=number("ZENITHGRID_TIMEOUT", 20.0, float),
            cache_ttl_seconds=number("ZENITHGRID_CACHE_TTL", 25, int),
        )
