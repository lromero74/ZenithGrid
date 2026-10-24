"""
Tests for app/config.py — Pydantic settings validators.

Ensures the JWT secret key default cannot accidentally ship to production.
"""

import logging
import os

import pytest
from pydantic import ValidationError

from app.config import Settings, DEFAULT_JWT_SECRET


class TestJwtSecretKeyValidator:
    """The default jwt_secret_key must not be accepted when environment=production."""

    def test_default_jwt_secret_rejected_in_production(self):
        """REGRESSION (sweep v2.160.4): a missing .env must not silently ship
        the publicly-known default JWT signing key."""
        with pytest.raises(ValidationError) as exc_info:
            Settings(environment="production", jwt_secret_key=DEFAULT_JWT_SECRET)
        assert "jwt_secret_key" in str(exc_info.value).lower()

    def test_default_jwt_secret_allowed_in_development(self, caplog):
        """In non-production environments the default is allowed but warns."""
        with caplog.at_level(logging.WARNING, logger="app.config"):
            s = Settings(environment="development", jwt_secret_key=DEFAULT_JWT_SECRET)
        assert s.jwt_secret_key == DEFAULT_JWT_SECRET
        assert any("jwt_secret_key" in r.message.lower() for r in caplog.records)

    def test_override_jwt_secret_accepted_in_production(self):
        """A real override works in production with no warning and no error."""
        s = Settings(
            environment="production",
            jwt_secret_key="a-real-non-default-secret-that-is-plausibly-unique",
        )
        assert s.jwt_secret_key != DEFAULT_JWT_SECRET

    def test_override_jwt_secret_accepted_in_development(self):
        """A real override works in development too."""
        s = Settings(
            environment="development",
            jwt_secret_key="dev-only-secret-still-not-default",
        )
        assert s.jwt_secret_key != DEFAULT_JWT_SECRET


class TestCorsOriginsValidator:
    """CORS is served with allow_credentials=True (app/main.py), so a wildcard
    origin is never valid — browsers reject it, and it would otherwise be an
    open reflection of any Origin. Production must not ship a wildcard."""

    PROD_SECRET = "a-real-non-default-secret-that-is-plausibly-unique"

    def test_wildcard_rejected_in_production(self):
        with pytest.raises(ValidationError) as exc_info:
            Settings(environment="production", cors_origins="*", jwt_secret_key=self.PROD_SECRET)
        assert "cors_origins" in str(exc_info.value).lower()

    def test_wildcard_rejected_even_when_mixed_with_real_origins(self):
        with pytest.raises(ValidationError):
            Settings(
                environment="production",
                cors_origins="https://example.com,*",
                jwt_secret_key=self.PROD_SECRET,
            )

    def test_wildcard_allowed_in_development_with_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.config"):
            s = Settings(environment="development", cors_origins="*")
        assert s.cors_origins == "*"
        assert any("cors_origins" in r.message.lower() for r in caplog.records)

    def test_explicit_origins_accepted_in_production(self):
        s = Settings(
            environment="production",
            cors_origins="https://bigtruckincrypto.com,https://www.bigtruckincrypto.com",
            jwt_secret_key=self.PROD_SECRET,
        )
        assert "bigtruckincrypto.com" in s.get_cors_origins_list()[0]


class TestSingleUserMode:
    """single_user_mode gates multi-user-only routers (friends, chat, games,
    account sharing) out of the compiled binary distribution -- a
    single-person local trading tool, not a multi-tenant service. See
    docs/PRPs/executable-licensing.md's "Product Scope Decision" section."""

    def test_defaults_false(self):
        assert Settings().single_user_mode is False

    def test_can_be_enabled(self):
        assert Settings(single_user_mode=True).single_user_mode is True


class TestStreamMarketDataSettings:
    @pytest.fixture(autouse=True)
    def _clean_stream_env(self, monkeypatch):
        """Delete ambient STREAM_* env vars for each test. Import-time dotenv
        loading (e.g. migrations.db_utils pulling in the production .env) writes
        them into os.environ, where they outrank defaults — _env_file=None only
        blocks the dotenv source, not real environ."""
        for key in [k for k in os.environ if k.upper().startswith(("STREAM_", "ZENITH_STREAM_"))]:
            monkeypatch.delenv(key, raising=False)

    def test_defaults_are_disabled_shadow_mode_with_no_canaries(self):
        # Ignore any ambient .env (e.g. production checkout) so defaults are asserted.
        settings = Settings(_env_file=None)

        assert settings.stream_market_data_enabled is False
        assert settings.stream_shadow_mode is True
        assert settings.stream_shadow_evaluation_enabled is False
        assert settings.stream_execution_enabled is False
        assert settings.stream_shared_rest_budget_enabled is False
        assert settings.stream_connection_shards == 12
        assert settings.stream_evaluation_workers == 8
        assert settings.stream_allowed_lateness_seconds == 1.5
        assert settings.get_stream_canary_routes() == []
        assert settings.get_stream_canary_bot_ids() == []
        assert settings.get_stream_acceptance_routes() == []

    def test_shared_rest_budget_has_an_explicit_environment_opt_in(self, monkeypatch, _clean_stream_env):
        monkeypatch.setenv("ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED", "true")

        settings = Settings(_env_file=None)

        assert settings.stream_shared_rest_budget_enabled is True

    def test_acceptance_routes_parse_exact_account_bot_and_category_user_scope(self):
        settings = Settings(
            _env_file=None,
            stream_market_data_enabled=True,
            stream_shadow_evaluation_enabled=True,
            stream_acceptance_routes="10:41:7, 11:42:8",
        )

        assert settings.get_stream_acceptance_routes() == [(10, 41, 7), (11, 42, 8)]

    @pytest.mark.parametrize("value", ["10:41", "10:41:7:9", "0:41:7", "10:-1:7", "10:41:nope"])
    def test_acceptance_routes_reject_malformed_or_nonpositive_scope(self, value):
        with pytest.raises((ValidationError, ValueError), match="acceptance|positive|invalid literal"):
            Settings(
                stream_market_data_enabled=True,
                stream_shadow_evaluation_enabled=True,
                stream_acceptance_routes=value,
            )

    def test_acceptance_routes_require_shadow_only_streaming(self):
        with pytest.raises(ValidationError, match="acceptance routes"):
            Settings(stream_acceptance_routes="10:41:7")

    def test_canary_routes_parse_exact_account_bot_and_category_user_scope(self):
        settings = Settings(stream_canary_routes="10:41:7, 11:42:8")

        assert settings.get_stream_canary_routes() == [(10, 41, 7), (11, 42, 8)]

    @pytest.mark.parametrize("value", ["10:41", "10:41:7:9", "0:41:7", "10:-1:7", "10:41:nope"])
    def test_canary_routes_reject_malformed_or_nonpositive_scope(self, value):
        with pytest.raises((ValidationError, ValueError), match="canary|positive|invalid literal"):
            Settings(stream_canary_routes=value)

    def test_canary_ids_parse_from_comma_separated_setting(self):
        settings = Settings(stream_canary_bot_ids="41, 42")

        assert settings.get_stream_canary_bot_ids() == [41, 42]

    @pytest.mark.parametrize("value", ["0", "-1", "41,0"])
    def test_canary_ids_reject_nonpositive_values(self, value):
        with pytest.raises(ValidationError, match="positive"):
            Settings(stream_canary_bot_ids=value)

    def test_canary_ids_reject_malformed_values(self):
        with pytest.raises(ValueError):
            Settings(stream_canary_bot_ids="41,not-an-id")

    def test_nonshadow_mode_without_explicit_execution_gate_remains_rest_owned(self):
        settings = Settings(
            _env_file=None,
            stream_market_data_enabled=True,
            stream_shadow_mode=False,
            stream_canary_routes="10:41:7",
        )

        assert settings.stream_execution_enabled is False

    def test_execution_gate_allows_explicit_bot_preferences_without_legacy_routes(self):
        settings = Settings(
            _env_file=None,
            stream_market_data_enabled=True,
            stream_shadow_mode=False,
            stream_execution_enabled=True,
        )
        assert settings.get_stream_canary_routes() == []

    def test_execution_gate_accepts_exact_canary_routes(self):
        settings = Settings(
            stream_market_data_enabled=True,
            stream_shadow_mode=False,
            stream_execution_enabled=True,
            stream_canary_routes="10:41:7",
        )

        assert settings.get_stream_canary_routes() == [(10, 41, 7)]

    def test_unsafe_connection_limit_is_rejected_at_settings_load(self):
        with pytest.raises(ValidationError, match="stream_connection_shards"):
            Settings(stream_connection_shards=0)

    @pytest.mark.parametrize("source_count", [0, 3])
    def test_unsafe_market_trade_source_count_is_rejected_at_settings_load(self, source_count):
        with pytest.raises(ValidationError, match="stream_market_trade_sources"):
            Settings(stream_market_trade_sources=source_count)

    def test_negative_stream_lateness_is_rejected_at_settings_load(self):
        with pytest.raises(ValidationError, match="stream_allowed_lateness_seconds"):
            Settings(stream_allowed_lateness_seconds=-1)

    def test_stream_evaluation_workers_are_bounded(self):
        with pytest.raises(ValidationError, match="stream_evaluation_workers"):
            Settings(stream_evaluation_workers=0)

    def test_stream_canonical_close_capacity_is_bounded(self):
        with pytest.raises(ValidationError, match="stream_canonical_close_requests_per_minute"):
            Settings(stream_canonical_close_requests_per_minute=361)

    def test_zero_stream_repair_interval_is_rejected_at_settings_load(self):
        with pytest.raises(ValidationError, match="stream_repair_interval_seconds"):
            Settings(stream_repair_interval_seconds=0)

    def test_stream_subscription_reconciliation_interval_is_bounded(self):
        with pytest.raises(ValidationError, match="stream_subscription_reconcile_seconds"):
            Settings(stream_subscription_reconcile_seconds=4)

    def test_stream_product_reconciliation_interval_is_bounded(self):
        with pytest.raises(ValidationError, match="stream_product_reconcile_seconds"):
            Settings(stream_product_reconcile_seconds=299)
