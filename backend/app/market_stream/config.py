"""Validated feature flags and safety limits for streaming market data."""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, PositiveInt, model_validator


@dataclass(frozen=True)
class StreamRestProfile:
    """How a host spends the shared public-REST budget.

    `conservative` preserves the historical allocation: history repair gets a
    single request per minute, which protects burstable hosts (Lightsail)
    whose CPU burst bank collapses under full-rate warmup. `standard` spends
    spare capacity on histories still warming (fedora.local, EC2) and sizes
    repair batches for it; the Coinbase throttle guard stays the same on both
    (the 0.2s physical pacer plus 429 backoff in public_market_data).
    """

    warmup_boost_enabled: bool
    warmup_canonical_reserve_per_minute: int
    repair_max_requests_per_batch: int
    repair_max_concurrency: int


STREAM_REST_PROFILES = {
    "conservative": StreamRestProfile(
        warmup_boost_enabled=False,
        warmup_canonical_reserve_per_minute=0,
        repair_max_requests_per_batch=8,
        repair_max_concurrency=2,
    ),
    "standard": StreamRestProfile(
        warmup_boost_enabled=True,
        warmup_canonical_reserve_per_minute=12,
        repair_max_requests_per_batch=32,
        repair_max_concurrency=8,
    ),
}


def resolve_stream_rest_profile(name: Any) -> StreamRestProfile:
    """Return the REST spending profile, staying conservative for unknown names."""
    if isinstance(name, str) and name in STREAM_REST_PROFILES:
        return STREAM_REST_PROFILES[name]
    return STREAM_REST_PROFILES["conservative"]


class StreamMarketDataConfig(BaseModel):
    enabled: bool = False
    shadow_mode: bool = True
    shadow_evaluation_enabled: bool = False
    execution_enabled: bool = False
    connection_shards: int = Field(default=12, ge=1, le=32)
    evaluation_workers: int = Field(default=8, ge=1, le=32)
    market_trade_sources: int = Field(default=2, ge=1, le=2)
    subscribe_chunk_size: int = Field(default=50, ge=1, le=250)
    subscribe_delay_seconds: float = Field(default=0.25, ge=0.125, le=10)
    allowed_lateness_seconds: float = Field(default=1.5, ge=0, le=30)
    repair_interval_seconds: int = Field(default=60, ge=1, le=300)
    subscription_reconcile_seconds: int = Field(default=60, ge=5, le=300)
    product_reconcile_seconds: int = Field(default=3600, ge=300, le=86400)
    stale_after_seconds: int = Field(default=10, ge=2, le=300)
    reconnect_max_seconds: int = Field(default=60, ge=5, le=600)
    parity_sample_size: int = Field(default=20, ge=0, le=200)
    canonical_close_requests_per_minute: int = Field(default=48, ge=4, le=360)
    shared_rest_budget_enabled: bool = False
    # T-cutover2 native-canonical behind a flag, default OFF.
    native_canonical_enabled: bool = False
    rest_profile: Literal["conservative", "standard"] = "conservative"
    canary_bot_ids: tuple[PositiveInt, ...] = ()  # Stopped subscription-only validation; never execution.
    canary_routes: tuple[tuple[PositiveInt, PositiveInt, PositiveInt], ...] = ()
    acceptance_routes: tuple[tuple[PositiveInt, PositiveInt, PositiveInt], ...] = ()

    @model_validator(mode="after")
    def validate_execution_gate(self) -> "StreamMarketDataConfig":
        if self.shadow_evaluation_enabled and (not self.enabled or not self.shadow_mode):
            raise ValueError("stream shadow evaluation requires shadow market data ingestion")
        if self.execution_enabled and (not self.enabled or self.shadow_mode):
            raise ValueError(
                "stream execution requires non-shadow ingestion"
            )
        if self.acceptance_routes and (
            not self.enabled or not self.shadow_mode or self.execution_enabled
        ):
            raise ValueError("stream acceptance routes require shadow-only stream ingestion")
        return self

    @classmethod
    def from_settings(cls, settings: Any) -> "StreamMarketDataConfig":
        return cls(
            enabled=settings.stream_market_data_enabled,
            shadow_mode=settings.stream_shadow_mode,
            shadow_evaluation_enabled=settings.stream_shadow_evaluation_enabled,
            execution_enabled=settings.stream_execution_enabled,
            connection_shards=settings.stream_connection_shards,
            evaluation_workers=settings.stream_evaluation_workers,
            market_trade_sources=settings.stream_market_trade_sources,
            subscribe_chunk_size=settings.stream_subscribe_chunk_size,
            subscribe_delay_seconds=settings.stream_subscribe_delay_seconds,
            allowed_lateness_seconds=settings.stream_allowed_lateness_seconds,
            repair_interval_seconds=settings.stream_repair_interval_seconds,
            subscription_reconcile_seconds=settings.stream_subscription_reconcile_seconds,
            product_reconcile_seconds=settings.stream_product_reconcile_seconds,
            stale_after_seconds=settings.stream_stale_after_seconds,
            reconnect_max_seconds=settings.stream_reconnect_max_seconds,
            parity_sample_size=settings.stream_parity_sample_size,
            canonical_close_requests_per_minute=settings.stream_canonical_close_requests_per_minute,
            shared_rest_budget_enabled=getattr(settings, "stream_shared_rest_budget_enabled", False),
            native_canonical_enabled=getattr(settings, "stream_native_canonical", False),
            rest_profile=settings.stream_rest_profile,
            canary_bot_ids=tuple(settings.get_stream_canary_bot_ids()),
            canary_routes=tuple(settings.get_stream_canary_routes()),
            acceptance_routes=tuple(settings.get_stream_acceptance_routes()),
        )
