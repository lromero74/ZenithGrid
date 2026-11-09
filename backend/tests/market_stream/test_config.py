import pytest
from pydantic import ValidationError
from types import SimpleNamespace

from app.market_stream.config import (
    STREAM_REST_PROFILES,
    StreamMarketDataConfig,
    resolve_stream_rest_profile,
)


def test_stream_config_is_disabled_and_shadow_only_by_default():
    config = StreamMarketDataConfig()

    assert config.enabled is False
    assert config.shadow_mode is True
    assert config.shadow_evaluation_enabled is False
    assert config.execution_enabled is False
    assert config.connection_shards == 12
    assert config.evaluation_workers == 8
    assert config.market_trade_sources == 2
    assert config.allowed_lateness_seconds == 1.5
    assert config.repair_interval_seconds == 60
    assert config.subscription_reconcile_seconds == 60
    assert config.product_reconcile_seconds == 3600
    assert config.canonical_close_requests_per_minute == 48
    assert config.rest_profile == "conservative"
    assert config.canary_bot_ids == ()
    assert config.canary_routes == ()


def test_execution_mode_without_execution_gate_remains_valid_but_cannot_own_routes():
    config = StreamMarketDataConfig(enabled=True, shadow_mode=False)

    assert config.execution_enabled is False


def test_execution_gate_allows_explicit_bot_preferences_without_legacy_allowlist():
    config = StreamMarketDataConfig(enabled=True, shadow_mode=False, execution_enabled=True)
    assert config.canary_routes == ()


def test_execution_mode_accepts_positive_exact_canary_routes():
    config = StreamMarketDataConfig(
        enabled=True,
        shadow_mode=False,
        execution_enabled=True,
        canary_routes=((10, 41, 7), (11, 42, 8)),
    )

    assert config.canary_routes == ((10, 41, 7), (11, 42, 8))


@pytest.mark.parametrize("value", [0, -1])
def test_canary_bot_ids_must_be_positive(value):
    with pytest.raises(ValidationError):
        StreamMarketDataConfig(canary_bot_ids=(value,))


@pytest.mark.parametrize("route", [(0, 41, 7), (10, -1, 7), (10, 41, 0)])
def test_canary_routes_must_be_fully_positive(route):
    with pytest.raises(ValidationError):
        StreamMarketDataConfig(canary_routes=(route,))


def test_stream_config_maps_all_application_settings():
    settings = SimpleNamespace(
        stream_market_data_enabled=True,
        stream_shadow_mode=False,
        stream_shadow_evaluation_enabled=False,
        stream_execution_enabled=True,
        stream_connection_shards=4,
        stream_evaluation_workers=6,
        stream_market_trade_sources=2,
        stream_subscribe_chunk_size=25,
        stream_subscribe_delay_seconds=0.5,
        stream_allowed_lateness_seconds=3.5,
        stream_repair_interval_seconds=7,
        stream_subscription_reconcile_seconds=45,
        stream_product_reconcile_seconds=1800,
        stream_stale_after_seconds=15,
        stream_reconnect_max_seconds=90,
        stream_parity_sample_size=12,
        stream_canonical_close_requests_per_minute=48,
        stream_rest_profile="standard",
        get_stream_canary_bot_ids=lambda: [41, 42],
        get_stream_canary_routes=lambda: [(10, 41, 7), (11, 42, 8)],
        get_stream_acceptance_routes=lambda: [],
    )

    config = StreamMarketDataConfig.from_settings(settings)

    assert config.model_dump() == {
        "enabled": True,
        "shadow_mode": False,
        "shadow_evaluation_enabled": False,
        "execution_enabled": True,
        "connection_shards": 4,
        "evaluation_workers": 6,
        "market_trade_sources": 2,
        "subscribe_chunk_size": 25,
        "subscribe_delay_seconds": 0.5,
        "allowed_lateness_seconds": 3.5,
        "repair_interval_seconds": 7,
        "subscription_reconcile_seconds": 45,
        "product_reconcile_seconds": 1800,
        "stale_after_seconds": 15,
        "reconnect_max_seconds": 90,
        "parity_sample_size": 12,
        "canonical_close_requests_per_minute": 48,
        "native_canonical_enabled": False,
        "shared_rest_budget_enabled": False,
        "rest_profile": "standard",
        "canary_bot_ids": (41, 42),
        "canary_routes": ((10, 41, 7), (11, 42, 8)),
        "acceptance_routes": (),
    }


def test_stream_config_rejects_unsafe_connection_limit_from_settings():
    settings = SimpleNamespace(
        stream_market_data_enabled=False,
        stream_shadow_mode=True,
        stream_shadow_evaluation_enabled=False,
        stream_execution_enabled=False,
        stream_connection_shards=0,
        stream_evaluation_workers=8,
        stream_market_trade_sources=2,
        stream_subscribe_chunk_size=50,
        stream_subscribe_delay_seconds=0.25,
        stream_allowed_lateness_seconds=2,
        stream_repair_interval_seconds=60,
        stream_subscription_reconcile_seconds=60,
        stream_product_reconcile_seconds=3600,
        stream_stale_after_seconds=10,
        stream_reconnect_max_seconds=60,
        stream_parity_sample_size=20,
        stream_canonical_close_requests_per_minute=48,
        stream_rest_profile="conservative",
        get_stream_canary_bot_ids=lambda: [],
        get_stream_canary_routes=lambda: [],
        get_stream_acceptance_routes=lambda: [],
    )

    with pytest.raises(ValidationError, match="connection_shards"):
        StreamMarketDataConfig.from_settings(settings)


@pytest.mark.parametrize("source_count", [0, 3])
def test_stream_config_rejects_unsafe_market_trade_source_count(source_count):
    with pytest.raises(ValidationError, match="market_trade_sources"):
        StreamMarketDataConfig(market_trade_sources=source_count)


def test_canonical_close_capacity_accepts_deployed_runtime_override():
    config = StreamMarketDataConfig(canonical_close_requests_per_minute=300)

    assert config.canonical_close_requests_per_minute == 300


def test_canonical_close_capacity_rejects_values_above_runtime_ceiling():
    with pytest.raises(ValidationError, match="canonical_close_requests_per_minute"):
        StreamMarketDataConfig(canonical_close_requests_per_minute=361)


def test_rest_profile_rejects_unknown_host_class():
    with pytest.raises(ValidationError, match="rest_profile"):
        StreamMarketDataConfig(rest_profile="lightsail-turbo")


def test_conservative_profile_keeps_legacy_repair_shape():
    profile = resolve_stream_rest_profile("conservative")

    assert profile.warmup_boost_enabled is False
    assert profile.repair_max_requests_per_batch == 8
    assert profile.repair_max_concurrency == 2


def test_standard_profile_enables_warmup_boost_with_canonical_reserve():
    profile = resolve_stream_rest_profile("standard")

    assert profile.warmup_boost_enabled is True
    assert profile.warmup_canonical_reserve_per_minute > 0
    assert profile.repair_max_requests_per_batch > 8
    assert profile.repair_max_concurrency > 2


@pytest.mark.parametrize("name", [None, "standard ", "BURSTABLE", 42, object()])
def test_unknown_rest_profile_names_stay_conservative(name):
    assert resolve_stream_rest_profile(name) is STREAM_REST_PROFILES["conservative"]
