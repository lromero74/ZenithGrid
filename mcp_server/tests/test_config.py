"""Environment configuration: defaults, validation, and never leaking secrets."""

from __future__ import annotations

import pytest

from zenithgrid_mcp.config import DEFAULT_BASE_URL, Config, ConfigError


def test_defaults_to_the_production_url_and_requires_credentials():
    with pytest.raises(ConfigError, match="ZENITHGRID_ACCESS_TOKEN"):
        Config.from_env({})
    cfg = Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "t"})
    assert cfg.base_url == DEFAULT_BASE_URL == "https://bigtruckincrypto.com"


def test_email_and_password_are_accepted_together_only():
    cfg = Config.from_env({"ZENITHGRID_EMAIL": "a@b.test", "ZENITHGRID_PASSWORD": "pw"})
    assert cfg.email == "a@b.test" and cfg.password == "pw"
    with pytest.raises(ConfigError, match="ZENITHGRID_PASSWORD"):
        Config.from_env({"ZENITHGRID_EMAIL": "a@b.test"})
    with pytest.raises(ConfigError, match="ZENITHGRID_EMAIL"):
        Config.from_env({"ZENITHGRID_PASSWORD": "pw"})


def test_optional_refresh_and_device_trust_tokens():
    cfg = Config.from_env(
        {
            "ZENITHGRID_ACCESS_TOKEN": "a",
            "ZENITHGRID_REFRESH_TOKEN": "r",
            "ZENITHGRID_EMAIL": "a@b.test",
            "ZENITHGRID_PASSWORD": "pw",
            "ZENITHGRID_DEVICE_TRUST_TOKEN": "d",
        }
    )
    assert (cfg.access_token, cfg.refresh_token, cfg.device_trust_token) == ("a", "r", "d")


def test_blank_values_count_as_unset():
    with pytest.raises(ConfigError):
        Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "   ", "ZENITHGRID_EMAIL": "", "ZENITHGRID_PASSWORD": ""})


@pytest.mark.parametrize(
    "url",
    [
        "http://bigtruckincrypto.com",
        "ftp://example.test",
        "bigtruckincrypto.com",
        "https://",
        "https://user:pw@host.test",
    ],
)
def test_unsafe_or_malformed_base_urls_are_refused(url):
    with pytest.raises(ConfigError):
        Config.from_env({"ZENITHGRID_BASE_URL": url, "ZENITHGRID_ACCESS_TOKEN": "t"})


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://127.0.0.1:8100", "http://[::1]:8000"])
def test_plain_http_is_allowed_only_for_loopback(url):
    assert Config.from_env({"ZENITHGRID_BASE_URL": url, "ZENITHGRID_ACCESS_TOKEN": "t"}).base_url == url


def test_trailing_slash_is_stripped():
    cfg = Config.from_env({"ZENITHGRID_BASE_URL": "https://zenith.test/", "ZENITHGRID_ACCESS_TOKEN": "t"})
    assert cfg.base_url == "https://zenith.test"


def test_numeric_settings_are_validated_and_clamped():
    cfg = Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "t", "ZENITHGRID_CACHE_TTL": "30", "ZENITHGRID_TIMEOUT": "10"})
    assert cfg.cache_ttl_seconds == 30 and cfg.timeout_seconds == 10
    with pytest.raises(ConfigError, match="ZENITHGRID_CACHE_TTL"):
        Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "t", "ZENITHGRID_CACHE_TTL": "abc"})
    # A model must not be able to turn the cache off or make it stale for ages.
    assert Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "t", "ZENITHGRID_CACHE_TTL": "0"}).cache_ttl_seconds >= 5
    assert Config.from_env({"ZENITHGRID_ACCESS_TOKEN": "t", "ZENITHGRID_CACHE_TTL": "99999"}).cache_ttl_seconds <= 120


def test_repr_and_str_never_contain_secrets():
    cfg = Config.from_env(
        {
            "ZENITHGRID_ACCESS_TOKEN": "tok-secret-1",
            "ZENITHGRID_REFRESH_TOKEN": "ref-secret-2",
            "ZENITHGRID_EMAIL": "me@example.test",
            "ZENITHGRID_PASSWORD": "pw-secret-3",
            "ZENITHGRID_DEVICE_TRUST_TOKEN": "dev-secret-4",
        }
    )
    text = repr(cfg) + str(cfg)
    for secret in ("tok-secret-1", "ref-secret-2", "pw-secret-3", "dev-secret-4"):
        assert secret not in text
