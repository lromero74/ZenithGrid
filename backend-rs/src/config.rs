//! Settings read from the same environment variables / `.env` file as the
//! Python backend's pydantic `Settings` (backend/app/config.py). Only the
//! fields the Rust side needs are loaded; names and defaults must match.

use std::env;

#[derive(Clone, Debug)]
pub struct Settings {
    pub database_url: String,
    pub redis_url: String,
    pub process_role: String,
    pub single_user_mode: bool,
    pub jwt_secret_key: String,
    pub jwt_algorithm: String,
    pub jwt_access_token_expire_minutes: i64,
    pub jwt_refresh_token_expire_days: i64,
    pub encryption_key: String,
    /// `public_signup_enabled` (backend/app/config.py, default true).
    /// Only POST /api/auth/signup reads it.
    pub public_signup_enabled: bool,
    pub mfa_email_code_lifetime_minutes: i64,
    pub environment: String,
    /// AI provider API keys (empty = unconfigured). Order matches
    /// `get_configured_ai_providers` in app/services/settings_service.py.
    pub anthropic_api_key: String,
    pub openai_api_key: String,
    pub gemini_api_key: String,
    pub grok_api_key: String,
    pub groq_api_key: String,
    pub muse_api_key: String,
    pub giphy_api_key: String,
    /// Stream evaluation engine flags (`StreamMarketDataConfig.from_settings`).
    /// Only the scan-telemetry endpoint needs them; defaults must match
    /// backend/app/config.py.
    pub stream_market_data_enabled: bool,
    pub stream_shadow_mode: bool,
    pub stream_shadow_evaluation_enabled: bool,
    pub stream_execution_enabled: bool,
    pub stream_canary_routes: String,
    /// Trading settings surfaced by GET /api/settings (backend/app/config.py).
    /// Only read here; the Python-side POST /api/settings owns mutation.
    pub coinbase_api_key: String,
    pub coinbase_api_secret: String,
    pub initial_btc_percentage: f64,
    pub dca_percentage: f64,
    pub max_btc_usage_percentage: f64,
    pub min_profit_percentage: f64,
    pub macd_fast_period: i64,
    pub macd_slow_period: i64,
    pub macd_signal_period: i64,
    pub candle_interval: String,
    /// Email transport (backend/app/config.py). Credentials are explicit
    /// IAM-user keys only; the Rust mailer never uses a default chain.
    pub email_provider: String,
    pub email_from_email: String,
    pub ses_sender_email: String,
    pub ses_region: String,
    pub ses_enabled: bool,
    pub aws_access_key_id: String,
    pub aws_secret_access_key: String,
    pub frontend_url: String,
    /// Rust-only override of the SES endpoint (parity capture server). Empty
    /// = https://email.{ses_region}.amazonaws.com.
    pub ses_endpoint_url: String,
}

/// Parse a pydantic-style boolean ("1/true/yes/on" true, "0/false/no/off" false).
pub fn parse_bool(raw: &str) -> Option<bool> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "1" | "true" | "t" | "yes" | "y" | "on" => Some(true),
        "0" | "false" | "f" | "no" | "n" | "off" => Some(false),
        _ => None,
    }
}

fn var(name: &str) -> Option<String> {
    // pydantic-settings matches env names case-insensitively; upper-case is
    // what every deployment uses.
    env::var(name.to_ascii_uppercase()).ok()
}

/// Convert the SQLAlchemy URL form (`postgresql+asyncpg://`) to a plain
/// libpq URL that sqlx accepts.
pub fn normalize_database_url(url: &str) -> String {
    for prefix in [
        "postgresql+asyncpg://",
        "postgresql+psycopg2://",
        "postgres+asyncpg://",
    ] {
        if let Some(rest) = url.strip_prefix(prefix) {
            return format!("postgresql://{rest}");
        }
    }
    url.to_string()
}

impl Settings {
    /// Load `.env` (if present, never overriding real env vars) then read vars.
    pub fn load(env_file: Option<&str>) -> anyhow::Result<Self> {
        if let Some(path) = env_file
            && std::path::Path::new(path).exists()
        {
            crate::dotenv::load_file(path)?;
        }
        Ok(Self::from_env())
    }

    pub fn from_env() -> Self {
        Settings {
            database_url: normalize_database_url(
                &var("database_url").unwrap_or_else(|| "sqlite+aiosqlite:///./trading.db".into()),
            ),
            redis_url: var("redis_url").unwrap_or_else(|| "redis://127.0.0.1:6379/0".into()),
            process_role: var("process_role").unwrap_or_else(|| "combined".into()),
            single_user_mode: var("single_user_mode")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(false),
            jwt_secret_key: var("jwt_secret_key").unwrap_or_default(),
            jwt_algorithm: var("jwt_algorithm").unwrap_or_else(|| "HS256".into()),
            jwt_access_token_expire_minutes: var("jwt_access_token_expire_minutes")
                .and_then(|v| v.parse().ok())
                .unwrap_or(30),
            jwt_refresh_token_expire_days: var("jwt_refresh_token_expire_days")
                .and_then(|v| v.parse().ok())
                .unwrap_or(7),
            encryption_key: var("encryption_key").unwrap_or_default(),
            public_signup_enabled: var("public_signup_enabled")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(true),
            mfa_email_code_lifetime_minutes: var("mfa_email_code_lifetime_minutes")
                .and_then(|v| v.parse().ok())
                .unwrap_or(5),
            environment: var("environment").unwrap_or_else(|| "development".into()),
            anthropic_api_key: var("anthropic_api_key").unwrap_or_default(),
            openai_api_key: var("openai_api_key").unwrap_or_default(),
            gemini_api_key: var("gemini_api_key").unwrap_or_default(),
            grok_api_key: var("grok_api_key").unwrap_or_default(),
            groq_api_key: var("groq_api_key").unwrap_or_default(),
            muse_api_key: var("muse_api_key").unwrap_or_default(),
            giphy_api_key: var("giphy_api_key").unwrap_or_default(),
            stream_market_data_enabled: var("stream_market_data_enabled")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(false),
            stream_shadow_mode: var("stream_shadow_mode")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(true),
            stream_shadow_evaluation_enabled: var("stream_shadow_evaluation_enabled")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(false),
            stream_execution_enabled: var("stream_execution_enabled")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(false),
            stream_canary_routes: var("stream_canary_routes").unwrap_or_default(),
            coinbase_api_key: var("coinbase_api_key").unwrap_or_default(),
            coinbase_api_secret: var("coinbase_api_secret").unwrap_or_default(),
            initial_btc_percentage: var("initial_btc_percentage")
                .and_then(|v| v.parse().ok())
                .unwrap_or(5.0),
            dca_percentage: var("dca_percentage")
                .and_then(|v| v.parse().ok())
                .unwrap_or(3.0),
            max_btc_usage_percentage: var("max_btc_usage_percentage")
                .and_then(|v| v.parse().ok())
                .unwrap_or(25.0),
            min_profit_percentage: var("min_profit_percentage")
                .and_then(|v| v.parse().ok())
                .unwrap_or(1.0),
            macd_fast_period: var("macd_fast_period")
                .and_then(|v| v.parse().ok())
                .unwrap_or(12),
            macd_slow_period: var("macd_slow_period")
                .and_then(|v| v.parse().ok())
                .unwrap_or(26),
            macd_signal_period: var("macd_signal_period")
                .and_then(|v| v.parse().ok())
                .unwrap_or(9),
            candle_interval: var("candle_interval").unwrap_or_else(|| "FIVE_MINUTE".into()),
            email_provider: var("email_provider").unwrap_or_else(|| "ses".into()),
            email_from_email: var("email_from_email").unwrap_or_default(),
            ses_sender_email: var("ses_sender_email").unwrap_or_default(),
            ses_region: var("ses_region").unwrap_or_else(|| "us-east-1".into()),
            ses_enabled: var("ses_enabled")
                .and_then(|v| parse_bool(&v))
                .unwrap_or(true),
            aws_access_key_id: var("aws_access_key_id").unwrap_or_default(),
            aws_secret_access_key: var("aws_secret_access_key").unwrap_or_default(),
            frontend_url: var("frontend_url").unwrap_or_default(),
            ses_endpoint_url: var("ses_endpoint_url").unwrap_or_default(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redis_url_defaults_to_ipv4_loopback() {
        // Python v3.54.2: "localhost" can resolve to ::1 first and stall under load.
        // SAFETY of the test: only asserts the default when the var is unset.
        if var("redis_url").is_none() {
            assert_eq!(Settings::from_env().redis_url, "redis://127.0.0.1:6379/0");
        }
    }

    #[test]
    fn database_url_drops_the_async_driver() {
        assert_eq!(
            normalize_database_url("postgresql+asyncpg://u:p@127.0.0.1:5433/zenithgrid"),
            "postgresql://u:p@127.0.0.1:5433/zenithgrid"
        );
        assert_eq!(
            normalize_database_url("postgresql://x/y"),
            "postgresql://x/y"
        );
    }

    #[test]
    fn booleans_parse_like_pydantic() {
        assert_eq!(parse_bool("True"), Some(true));
        assert_eq!(parse_bool(" off "), Some(false));
        assert_eq!(parse_bool("maybe"), None);
    }
}
