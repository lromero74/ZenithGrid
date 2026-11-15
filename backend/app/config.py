import logging
from typing import List, Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

DEFAULT_JWT_SECRET = "jwt-secret-key-change-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",  # Ignore unknown fields in .env
    )

    # Coinbase API - Legacy HMAC (if using old keys)
    coinbase_api_key: str = ""
    coinbase_api_secret: str = ""

    # Coinbase CDP API - New EC private key method (recommended)
    coinbase_cdp_key_file: str = ""  # Path to cdp_api_key.json file
    coinbase_cdp_key_name: str = ""  # API key name from CDP
    coinbase_cdp_private_key: str = ""  # EC private key from CDP

    @field_validator("coinbase_cdp_private_key")
    @classmethod
    def convert_newlines(cls, v: str) -> str:
        """Convert literal \\n to actual newlines in private key"""
        if v:
            return v.replace("\\n", "\n")
        return v

    # System AI Provider (for news analysis, coin categorization, YouTube analysis)
    # Options: claude, gemini, grok, groq, openai
    system_ai_provider: str = "claude"

    # AI Provider API Keys
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    grok_api_key: str = ""  # x.AI Grok API
    groq_api_key: str = ""  # Groq API (Llama models - 14,400 RPD free tier)
    openai_api_key: str = ""
    muse_api_key: str = ""  # Meta Model API (dev.meta.ai) — OpenAI-compatible
    muse_model: str = "muse-spark-1.2"  # override via MUSE_MODEL env

    # Database
    database_url: str = "sqlite+aiosqlite:///./trading.db"
    # Numeric loopback on purpose: "localhost" makes every new pooled
    # connection resolve through asyncio's shared thread pool, which stalls
    # under load and cost the trader its leader lease (see test_redis_url_default).
    redis_url: str = "redis://127.0.0.1:6379/0"   # DB 0: rate limiting / general cache

    # Ethereum RPC URL (optional override for DEX features).
    # When empty, DexWalletService falls back to a public-node RPC.
    # For production DEX use, set this to an Infura/Alchemy/etc. endpoint via env.
    ethereum_rpc_url: str = ""

    # Local TTS fallback (Kokoro ONNX) used when Microsoft edge-tts is blocked.
    # Empty dir = backend/tts_models. Fetch files with scripts/fetch_tts_fallback_model.py.
    tts_fallback_model_dir: str = ""
    tts_fallback_threads: int = 2  # onnxruntime intra-op threads (keep trader CPU free)

    # Security
    # CORS origins as comma-separated string (parsed to list via validator)
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    @field_validator("cors_origins")
    @classmethod
    def parse_cors_origins(cls, v: str) -> str:
        """Validate CORS origins format (comma-separated URLs)"""
        # Just validate it's a string - actual parsing happens in main.py
        return v

    @model_validator(mode="after")
    def reject_wildcard_cors_in_production(self) -> "Settings":
        """CORSMiddleware is added with allow_credentials=True (app/main.py), so
        a wildcard origin is never a safe combination — it would let any site
        make credentialed requests. Reject it outright in production; warn in
        development/test so a stray "*" doesn't silently ship.

        A model_validator (not a field_validator) so `environment` — declared
        later in this class — is guaranteed to already be resolved.
        """
        origins = self.get_cors_origins_list()
        if "*" in origins:
            env = (self.environment or "development").lower()
            if env == "production":
                raise ValueError(
                    "cors_origins must not include a wildcard '*' in production "
                    "(allow_credentials=True makes this an open CORS misconfiguration) "
                    "— set explicit origins in .env"
                )
            logger.warning(
                "cors_origins includes a wildcard '*' — this is only safe outside "
                "production (environment=%s)",
                env,
            )
        return self

    def get_cors_origins_list(self) -> List[str]:
        """Get CORS origins as a list"""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # Environment: "development" | "production" | "test"
    environment: str = "development"
    # "combined" preserves the single-process deployment; "web" skips all
    # trading loops; "trader" runs them behind the Redis leader lease.
    process_role: str = "combined"

    # Loop stall watchdog (stack attribution of event-loop stalls); disable with LOOP_STALL_WATCHDOG_ENABLED=false.
    loop_stall_watchdog_enabled: bool = True

    # Always-on low-rate loop CPU sampler (busy-time attribution); disable with LOOP_CPU_SAMPLER_ENABLED=false.
    loop_cpu_sampler_enabled: bool = True

    # GC tuning (app/services/gc_tuning.py): raise gen0/1/2 thresholds and periodically freeze the long-lived
    # heap so full collections stop scanning it. Disable with GC_TUNING_ENABLED=false.
    gc_tuning_enabled: bool = True
    gc_threshold0: int = Field(default=20000, ge=1)
    gc_threshold1: int = Field(default=20, ge=1)
    gc_threshold2: int = Field(default=20, ge=1)
    gc_freeze_initial_delay_seconds: int = Field(default=300, ge=1)
    gc_freeze_interval_seconds: int = Field(default=1200, ge=1)

    # Coinbase streaming market data is shadow-only and disabled until the
    # phased acceptance gates in docs/PRPs/coinbase-streaming-market-data.md pass.
    stream_market_data_enabled: bool = False
    stream_shadow_mode: bool = True
    stream_shadow_evaluation_enabled: bool = False
    stream_execution_enabled: bool = False
    stream_connection_shards: int = Field(default=12, ge=1, le=32)
    stream_evaluation_workers: int = Field(default=8, ge=1, le=32)
    stream_market_trade_sources: int = Field(default=2, ge=1, le=2)
    stream_subscribe_chunk_size: int = Field(default=50, ge=1, le=250)
    stream_subscribe_delay_seconds: float = Field(default=0.25, ge=0.125, le=10)
    stream_allowed_lateness_seconds: float = Field(default=1.5, ge=0, le=30)
    stream_repair_interval_seconds: int = Field(default=60, ge=1, le=300)
    stream_subscription_reconcile_seconds: int = Field(default=60, ge=5, le=300)
    stream_product_reconcile_seconds: int = Field(default=3600, ge=300, le=86400)
    stream_stale_after_seconds: int = Field(default=10, ge=2, le=300)
    stream_reconnect_max_seconds: int = Field(default=60, ge=5, le=600)
    stream_parity_sample_size: int = Field(default=20, ge=0, le=200)
    stream_canonical_close_requests_per_minute: int = Field(default=48, ge=4, le=360)
    stream_shared_rest_budget_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "stream_shared_rest_budget_enabled", "ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED"
        ),
    )
    # T-cutover2 native-canonical: exchange-native slow candles win over 1m
    # rollups and are fetched at close. Default OFF: flag-off is byte-identical.
    stream_native_canonical: bool = False
    # Shared public-REST spending profile: "conservative" (default) preserves
    # the historical 1-request/minute history-repair trickle for burstable
    # hosts (Lightsail); "standard" spends spare capacity on warming histories
    # (fedora.local, EC2). See docs/DEPLOYMENT.md "Stream warmup tuning".
    stream_rest_profile: Literal["conservative", "standard"] = "conservative"
    # Market-data source: "internal" (default) runs our own websocket ingest; "external"
    # follows a close feed published by another process (see market_stream/external_source.py).
    stream_market_source: Literal["internal", "external"] = Field(
        default="internal",
        validation_alias=AliasChoices("stream_market_source", "ZENITH_MARKET_STREAM_SOURCE"),
    )
    stream_external_namespace: str = Field(
        default="zenith:market-stream-rs",
        validation_alias=AliasChoices(
            "stream_external_namespace", "ZENITH_MARKET_STREAM_EXTERNAL_NAMESPACE",
        ),
    )
    stream_external_stale_seconds: float = Field(
        default=180.0, gt=0,
        validation_alias=AliasChoices(
            "stream_external_stale_seconds", "ZENITH_MARKET_STREAM_EXTERNAL_STALE_SECONDS",
        ),
    )
    # Stopped-bot public subscription validation only; executable ownership uses exact routes.
    stream_canary_bot_ids: str = ""
    stream_canary_routes: str = ""
    # Exact shadow-only routes whose stream evidence may admit the first paper canary.
    stream_acceptance_routes: str = ""

    @model_validator(mode="after")
    def validate_stream_execution_gate(self) -> "Settings":
        self.get_stream_canary_bot_ids()
        self.get_stream_canary_routes()
        acceptance_routes = self.get_stream_acceptance_routes()
        if self.stream_shadow_evaluation_enabled and (
            not self.stream_market_data_enabled or not self.stream_shadow_mode
        ):
            raise ValueError("stream shadow evaluation requires shadow market data ingestion")
        if acceptance_routes and (
            not self.stream_market_data_enabled
            or not self.stream_shadow_mode
            or self.stream_execution_enabled
        ):
            raise ValueError("stream acceptance routes require shadow-only stream ingestion")
        if self.stream_execution_enabled and (
            not self.stream_market_data_enabled or self.stream_shadow_mode
        ):
            raise ValueError(
                "stream execution requires non-shadow ingestion"
            )
        if self.stream_execution_enabled and self.stream_canonical_close_requests_per_minute <= 3:
            raise ValueError("stream execution requires canonical close capacity beyond the replay reserve")
        return self

    def get_stream_canary_routes(self) -> List[tuple[int, int, int]]:
        """Return exact account, bot, and category-user canary routes."""
        if not self.stream_canary_routes.strip():
            return []
        routes = []
        for value in self.stream_canary_routes.split(","):
            parts = value.strip().split(":")
            if len(parts) != 3:
                raise ValueError("stream_canary_routes must use account_id:bot_id:category_user_id")
            route = tuple(int(part.strip()) for part in parts)
            if any(scope_id <= 0 for scope_id in route):
                raise ValueError("stream_canary_routes must contain only positive integers")
            routes.append(route)
        return routes

    def get_stream_acceptance_routes(self) -> List[tuple[int, int, int]]:
        """Return exact shadow-only account, bot, and category-user evidence routes."""
        if not self.stream_acceptance_routes.strip():
            return []
        routes = []
        for value in self.stream_acceptance_routes.split(","):
            parts = value.strip().split(":")
            if len(parts) != 3:
                raise ValueError("stream_acceptance_routes must use account_id:bot_id:category_user_id")
            route = tuple(int(part.strip()) for part in parts)
            if any(scope_id <= 0 for scope_id in route):
                raise ValueError("stream_acceptance_routes must contain only positive integers")
            if route in routes:
                raise ValueError("stream_acceptance_routes cannot contain duplicates")
            routes.append(route)
        return routes

    def get_stream_canary_bot_ids(self) -> List[int]:
        """Return stopped bots allowed to contribute subscription-only candle requirements."""
        if not self.stream_canary_bot_ids.strip():
            return []
        ids = [int(value.strip()) for value in self.stream_canary_bot_ids.split(",") if value.strip()]
        if any(bot_id <= 0 for bot_id in ids):
            raise ValueError("stream_canary_bot_ids must contain only positive integers")
        return ids

    # True for the compiled binary distribution (a single-person local
    # trading tool) -- gates out routers that only make sense with more than
    # one real user on the instance (friends, chat, games, account sharing).
    # Set automatically by the installer's /api/configure when it detects a
    # binary distribution; false (the default) for the standard multi-user
    # deployment. See docs/PRPs/executable-licensing.md's "Product Scope
    # Decision" section.
    single_user_mode: bool = False

    @field_validator("process_role")
    @classmethod
    def validate_process_role(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in {"combined", "web", "trader"}:
            raise ValueError("process_role must be combined, web, or trader")
        return normalized

    # JWT Authentication
    jwt_secret_key: str = DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 30
    jwt_refresh_token_expire_days: int = 7

    @field_validator("jwt_secret_key")
    @classmethod
    def require_non_default_secret_in_production(cls, v: str, info) -> str:
        """Reject the publicly-known default JWT signing key in production.

        In development/test, the default is permitted but logs a loud warning so
        operators notice. Prevents a missing .env from silently shipping with a
        known-public secret (sweep v2.160.4 finding).
        """
        if v == DEFAULT_JWT_SECRET:
            env = (info.data.get("environment") or "development").lower()
            if env == "production":
                raise ValueError(
                    "jwt_secret_key is still set to the default — override it in .env "
                    "before running in production"
                )
            logger.warning(
                "jwt_secret_key is using the default — override it in .env before "
                "deploying to production (environment=%s)",
                env,
            )
        return v

    # Encryption key for API credentials at rest (Fernet key)
    encryption_key: str = ""

    # Giphy API (for chat GIF support)
    giphy_api_key: str = ""

    # Email Configuration
    # Options: none, ses, smtp. "ses" preserves the historical production default.
    email_provider: str = "ses"
    email_from_email: str = ""
    email_from_name: str = "ZenithGrid"

    # SMTP Configuration (useful for home installs with Gmail/Outlook/Fastmail/etc.)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False

    # Email / SES Configuration
    ses_region: str = "us-east-1"
    ses_sender_email: str = ""  # Must be set in .env (e.g. noreply@yourdomain.com)
    ses_enabled: bool = True
    # AWS IAM-user credentials for SES. When set, they are passed explicitly to
    # boto3 (required on hosts whose instance role can't send via SES — e.g. AWS
    # Lightsail). When blank, boto3 falls back to its default credential chain
    # (env vars / ~/.aws / instance role).
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    # Private S3 namespace for brand.json and images/. Empty keeps local
    # filesystem branding available for development and offline tests.
    zenith_branding_s3_bucket: str = ""
    zenith_branding_s3_prefix: str = ""
    zenith_branding_s3_region: str = "us-east-1"
    frontend_url: str = ""  # Must be set in .env (e.g. https://yourdomain.com)
    public_signup_enabled: bool = True
    mfa_email_code_lifetime_minutes: int = 5

    # Trading Parameters
    initial_btc_percentage: float = 5.0
    dca_percentage: float = 3.0
    max_btc_usage_percentage: float = 25.0
    min_profit_percentage: float = 1.0

    @property
    def is_postgres(self) -> bool:
        return "postgresql" in self.database_url

    # MACD Parameters
    macd_fast_period: int = 12
    macd_slow_period: int = 26
    macd_signal_period: int = 9

    # Candle/Chart Parameters
    # Valid intervals: ONE_MINUTE, FIVE_MINUTE, FIFTEEN_MINUTE, THIRTY_MINUTE, ONE_HOUR, TWO_HOUR, SIX_HOUR, ONE_DAY
    candle_interval: str = "FIVE_MINUTE"  # Default to 5-minute candles


settings = Settings()


# Billing / usage-dashboard URLs per AI provider — single source for the routers
# that surface them (ai_credentials_router, system_router) so a URL change is made
# in exactly one place. Keyed by the internal provider id.
AI_PROVIDER_BILLING_URLS = {
    "claude": "https://console.anthropic.com/settings/usage",
    "gemini": "https://aistudio.google.com/app/apikey",
    "grok": "https://console.x.ai/",
    "groq": "https://console.groq.com/keys",
    "openai": "https://platform.openai.com/usage",
    "muse": "https://dev.meta.ai/",
}
