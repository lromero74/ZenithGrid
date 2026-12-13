//! Port of the AI batch: app/routers/ai_credentials_router.py (per-user
//! provider credentials CRUD + status), the `GET /api/ai-providers` route in
//! app/routers/system_router.py, and app/routers/ai_cost_router.py
//! (`GET /api/ai/cost-summary`).
//!
//! Fidelity notes (checked against the Python sources):
//! - API keys are Fernet-encrypted at rest exactly like app/encryption.py:
//!   the first `ENCRYPTION_KEY` encrypts, every key decrypts (see
//!   routes/mfa.rs `decrypt_value`). Responses never carry ciphertext, only
//!   `_api_key_preview` (`...` + last 4 plaintext chars, `...` when short).
//! - `GET /api/ai-credentials` orders by provider; cost buckets sort by
//!   (provider, model) / provider, like Python's `sorted()` (byte order).
//! - `GET /api/ai-credentials/status` lists providers in the fixed
//!   claude/gemini/grok/groq/openai/muse order with billing URLs from the
//!   same map as `AI_PROVIDER_BILLING_URLS` in app/config.py.
//! - Cost `days` uses FastAPI's plain `int = 7` parsing (params.rs) with the
//!   manual 1..=365 range check; provider slugs (`openai` -> `gpt`,
//!   empty -> `unknown`) and the `(legacy)` model bucket match
//!   ai_cost_router.py; money rounds with `py_round(x, 6)` and totals sum
//!   the rounded provider rows, exactly like Python.
//! - Deliberately NOT ported: nothing on this batch needs live network or
//!   process-local state, so no PYTHON_ONLY hold applies.

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::{DateTime, NaiveDate, NaiveDateTime};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pyfmt::py_round;
use crate::pytime::{isoformat, opt_iso, utcnow};

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/ai-credentials",
            get(list_credentials).post(create_credential),
        )
        .route("/api/ai-credentials/status", get(providers_status))
        .route(
            "/api/ai-credentials/{provider}",
            get(get_credential)
                .put(update_credential)
                .delete(delete_credential),
        )
        .route("/api/ai-providers", get(ai_providers))
        .route("/api/ai/cost-summary", get(cost_summary))
}

const SETTINGS_WRITE: &str = "settings:write";

/// `VALID_PROVIDERS` in ai_credentials_router.py (order sets the 400 text).
const VALID_PROVIDERS: [&str; 6] = ["claude", "gemini", "grok", "groq", "muse", "openai"];
const PROVIDER_LIST: &str = "claude, gemini, grok, groq, muse, openai";

const MAX_DAYS: i64 = 365;
const LEGACY_MODEL_LABEL: &str = "(legacy)";

/// Billing URLs: `AI_PROVIDER_BILLING_URLS` in app/config.py (single source
/// there; copied here so the two info endpoints agree byte-for-byte).
const BILLING_CLAUDE: &str = "https://console.anthropic.com/settings/usage";
const BILLING_GEMINI: &str = "https://aistudio.google.com/app/apikey";
const BILLING_GROK: &str = "https://console.x.ai/";
const BILLING_GROQ: &str = "https://console.groq.com/keys";
const BILLING_OPENAI: &str = "https://platform.openai.com/usage";
const BILLING_MUSE: &str = "https://dev.meta.ai/";

#[derive(Debug, Clone, sqlx::FromRow)]
struct CredentialRow {
    id: i32,
    provider: String,
    api_key: String,
    is_active: Option<bool>,
    created_at: Option<NaiveDateTime>,
    updated_at: Option<NaiveDateTime>,
    last_used_at: Option<NaiveDateTime>,
}

const CREDENTIAL_COLUMNS: &str =
    "id, provider, api_key, is_active, created_at, updated_at, last_used_at";

/// `app.encryption.encrypt_value` (Fernet, first key encrypts).
fn encrypt_value(plaintext: &str, encryption_key: &str) -> ApiResult<String> {
    if plaintext.is_empty() {
        return Ok(String::new());
    }
    let first = encryption_key
        .split(',')
        .map(str::trim)
        .find(|k| !k.is_empty())
        .ok_or_else(|| ApiError::internal("missing encryption key"))?;
    let f = fernet::Fernet::new(first).ok_or_else(|| ApiError::internal("bad encryption key"))?;
    Ok(f.encrypt(plaintext.as_bytes()))
}

/// `_api_key_preview` in ai_credentials_router.py: last 4 plaintext chars
/// (`...XXXX`), `...` when empty or short. Encrypted rows decrypt first.
fn api_key_preview(api_key: &str, encryption_key: &str) -> ApiResult<String> {
    if api_key.is_empty() {
        return Ok("...".to_string());
    }
    let plain = if api_key.starts_with("gAAAAA") {
        crate::routes::mfa::decrypt_value(api_key, encryption_key)?
    } else {
        api_key.to_string()
    };
    let chars: Vec<char> = plain.chars().collect();
    if chars.len() > 4 {
        Ok(format!(
            "...{}",
            chars[chars.len() - 4..].iter().collect::<String>()
        ))
    } else {
        Ok("...".to_string())
    }
}

/// `AICredentialResponse` JSON (never carries the key, only its preview).
fn credential_json(row: &CredentialRow, encryption_key: &str) -> ApiResult<Value> {
    let created_at = row
        .created_at
        .as_ref()
        .ok_or_else(|| ApiError::internal("ai credential created_at is None"))?;
    let updated_at = row
        .updated_at
        .as_ref()
        .ok_or_else(|| ApiError::internal("ai credential updated_at is None"))?;
    let is_active = row
        .is_active
        .ok_or_else(|| ApiError::internal("ai credential is_active is None"))?;
    Ok(json!({
        "id": row.id,
        "provider": row.provider,
        "is_active": is_active,
        "has_api_key": !row.api_key.is_empty(),
        "api_key_preview": api_key_preview(&row.api_key, encryption_key)?,
        "created_at": isoformat(created_at),
        "updated_at": isoformat(updated_at),
        "last_used_at": opt_iso(&row.last_used_at),
    }))
}

fn valid_provider(raw: &str) -> Result<String, ApiError> {
    let provider = raw.to_lowercase();
    if !VALID_PROVIDERS.contains(&provider.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Invalid provider '{provider}'. Must be one of: {PROVIDER_LIST}"
        )));
    }
    Ok(provider)
}

async fn fetch_credential(
    state: &AppState,
    user_id: i32,
    provider: &str,
) -> Result<Option<CredentialRow>, ApiError> {
    sqlx::query_as(&format!(
        "SELECT {CREDENTIAL_COLUMNS} FROM content.ai_provider_credentials \
         WHERE user_id = $1 AND provider = $2"
    ))
    .bind(user_id)
    .bind(provider)
    .fetch_optional(&state.db)
    .await
    .map_err(ApiError::from)
}

/// GET /api/ai-credentials
async fn list_credentials(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<CredentialRow> = sqlx::query_as(&format!(
        "SELECT {CREDENTIAL_COLUMNS} FROM content.ai_provider_credentials \
         WHERE user_id = $1 ORDER BY provider"
    ))
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let key = &state.settings.encryption_key;
    let out: Vec<Value> = rows
        .iter()
        .map(|r| credential_json(r, key))
        .collect::<Result<_, _>>()?;
    Ok(Json(Value::Array(out)))
}

/// GET /api/ai-credentials/status
async fn providers_status(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<(String, bool, bool)> = sqlx::query_as(
        "SELECT provider, api_key <> '', COALESCE(is_active, FALSE) \
         FROM content.ai_provider_credentials WHERE user_id = $1",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let flags: HashMap<String, (bool, bool)> = rows
        .into_iter()
        .map(|(provider, has_key, is_active)| (provider, (has_key, is_active)))
        .collect();

    // The Python drift monitor writes this shared snapshot once per check.
    let snapshot: Option<String> =
        sqlx::query_scalar("SELECT value FROM system.settings WHERE key = 'ai_drift_status'")
            .fetch_optional(&state.db)
            .await?
            .flatten();
    let snapshot: Value = snapshot
        .and_then(|value| serde_json::from_str(&value).ok())
        .unwrap_or_default();

    let settings = &state.settings;
    // Match the order of Python's providers_info.
    let providers = [
        (
            "claude",
            "Anthropic (Claude)",
            BILLING_CLAUDE,
            &settings.anthropic_api_key,
            None,
        ),
        (
            "gemini",
            "Google Gemini",
            BILLING_GEMINI,
            &settings.gemini_api_key,
            None,
        ),
        (
            "grok",
            "xAI (Grok)",
            BILLING_GROK,
            &settings.grok_api_key,
            None,
        ),
        (
            "groq",
            "Groq (Llama 3.1 70B)",
            BILLING_GROQ,
            &settings.groq_api_key,
            Some("14,400 RPD"),
        ),
        (
            "openai",
            "OpenAI (GPT)",
            BILLING_OPENAI,
            &settings.openai_api_key,
            None,
        ),
        (
            "muse",
            "Meta (Muse)",
            BILLING_MUSE,
            &settings.muse_api_key,
            None,
        ),
    ];
    let status = providers
        .into_iter()
        .map(|(provider, name, billing_url, system_key, free_tier)| {
            let (has_user_key, is_active) = flags.get(provider).copied().unwrap_or_default();
            let drift = &snapshot["providers"][provider];
            json!({
                "provider": provider,
                "name": name,
                "billing_url": billing_url,
                "has_user_key": has_user_key,
                "has_system_key": !system_key.is_empty(),
                "is_active": is_active,
                "free_tier": free_tier,
                "drift_status": drift["status"].as_str(),
                "drift_reason": drift["reason"].as_str(),
                "drift_model_live": drift["model_live"].as_bool(),
                "drift_error_class": drift["last_error_class"].as_str(),
                "drift_since": drift_timestamp(&drift["since"]),
                "drift_checked_at": drift_timestamp(&drift["checked_at"]),
            })
        })
        .collect();
    Ok(Json(Value::Array(status)))
}

fn drift_timestamp(value: &Value) -> Option<String> {
    let raw = value.as_str()?;
    if let Ok(dt) = DateTime::parse_from_rfc3339(raw) {
        let time = isoformat(&dt.naive_local());
        return Some(if dt.offset().local_minus_utc() == 0 {
            format!("{time}Z")
        } else {
            format!("{time}{}", dt.format("%:z"))
        });
    }
    let time = NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S%.f")
        .or_else(|_| NaiveDateTime::parse_from_str(raw, "%Y-%m-%d %H:%M:%S%.f"))
        .ok()
        .or_else(|| {
            NaiveDate::parse_from_str(raw, "%Y-%m-%d")
                .ok()?
                .and_hms_opt(0, 0, 0)
        })?;
    Some(isoformat(&time))
}

/// POST /api/ai-credentials (create or update + reactivate).
async fn create_credential(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SETTINGS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (provider, api_key) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_str(&mut errors, o, o, "provider"),
            jbody::req_str(&mut errors, o, o, "api_key"),
        ),
    };
    errors.finish()?;
    let (provider, api_key) = (provider.expect("validated"), api_key.expect("validated"));
    let provider = valid_provider(&provider)?;
    let key = &state.settings.encryption_key;
    let encrypted = encrypt_value(&api_key, key)?;
    let now = utcnow();
    if fetch_credential(&state, user.user.id, &provider)
        .await?
        .is_some()
    {
        sqlx::query(
            "UPDATE content.ai_provider_credentials \
             SET api_key = $1, is_active = TRUE, updated_at = $2 \
             WHERE user_id = $3 AND provider = $4",
        )
        .bind(&encrypted)
        .bind(now)
        .bind(user.user.id)
        .bind(&provider)
        .execute(&state.db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO content.ai_provider_credentials \
             (user_id, provider, api_key, is_active, created_at, updated_at) \
             VALUES ($1, $2, $3, TRUE, $4, $4)",
        )
        .bind(user.user.id)
        .bind(&provider)
        .bind(&encrypted)
        .bind(now)
        .execute(&state.db)
        .await?;
    }
    let row = fetch_credential(&state, user.user.id, &provider)
        .await?
        .ok_or_else(|| ApiError::internal("ai credential missing after write"))?;
    Ok(Json(credential_json(&row, key)?))
}

/// GET /api/ai-credentials/{provider}
async fn get_credential(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw): Path<String>,
) -> ApiResult<Json<Value>> {
    let provider = valid_provider(&raw)?;
    let row = fetch_credential(&state, user.user.id, &provider).await?;
    match row {
        None => Err(ApiError::not_found(format!(
            "No credential found for provider '{provider}'"
        ))),
        Some(row) => Ok(Json(credential_json(&row, &state.settings.encryption_key)?)),
    }
}

/// PUT /api/ai-credentials/{provider}
async fn update_credential(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SETTINGS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (api_key, is_active) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "api_key"),
            jbody::opt_bool_present(&mut errors, o, "is_active"),
        ),
    };
    errors.finish()?;
    let (api_key, is_active) = (api_key.expect("validated"), is_active.expect("validated"));
    let provider = valid_provider(&raw)?;
    if fetch_credential(&state, user.user.id, &provider)
        .await?
        .is_none()
    {
        return Err(ApiError::not_found(format!(
            "No credential found for provider '{provider}'"
        )));
    }
    let key = &state.settings.encryption_key;
    let encrypted = api_key.map(|k| encrypt_value(&k, key)).transpose()?;
    let now = utcnow();
    sqlx::query(
        "UPDATE content.ai_provider_credentials \
         SET api_key = COALESCE($1, api_key), \
             is_active = COALESCE($2, is_active), \
             updated_at = $3 \
         WHERE user_id = $4 AND provider = $5",
    )
    .bind(encrypted)
    .bind(is_active)
    .bind(now)
    .bind(user.user.id)
    .bind(&provider)
    .execute(&state.db)
    .await?;
    let row = fetch_credential(&state, user.user.id, &provider)
        .await?
        .ok_or_else(|| ApiError::internal("ai credential missing after write"))?;
    Ok(Json(credential_json(&row, key)?))
}

/// DELETE /api/ai-credentials/{provider}
async fn delete_credential(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SETTINGS_WRITE)?;
    let provider = valid_provider(&raw)?;
    if fetch_credential(&state, user.user.id, &provider)
        .await?
        .is_none()
    {
        return Err(ApiError::not_found(format!(
            "No credential found for provider '{provider}'"
        )));
    }
    sqlx::query("DELETE FROM content.ai_provider_credentials WHERE user_id = $1 AND provider = $2")
        .bind(user.user.id)
        .bind(&provider)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"message": format!("AI credential for '{provider}' deleted successfully")}),
    ))
}

/// GET /api/ai-providers (system_router.py shape: keyed object, no muse).
async fn ai_providers(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    let _ = user;
    let s = &state.settings;
    let entry = |name: &str, billing_url: &str, key: &str, free_tier: Option<&str>| {
        let mut o = Map::new();
        o.insert("name".to_string(), Value::String(name.to_string()));
        o.insert(
            "billing_url".to_string(),
            Value::String(billing_url.to_string()),
        );
        o.insert("has_api_key".to_string(), Value::Bool(!key.is_empty()));
        if let Some(tier) = free_tier {
            o.insert("free_tier".to_string(), Value::String(tier.to_string()));
        }
        Value::Object(o)
    };
    let mut providers = Map::new();
    providers.insert(
        "anthropic".to_string(),
        entry(
            "Anthropic (Claude)",
            BILLING_CLAUDE,
            &s.anthropic_api_key,
            None,
        ),
    );
    providers.insert(
        "gemini".to_string(),
        entry("Google Gemini", BILLING_GEMINI, &s.gemini_api_key, None),
    );
    providers.insert(
        "grok".to_string(),
        entry("xAI (Grok)", BILLING_GROK, &s.grok_api_key, None),
    );
    providers.insert(
        "groq".to_string(),
        entry(
            "Groq (Llama 3.1 70B)",
            BILLING_GROQ,
            &s.groq_api_key,
            Some("14,400 RPD"),
        ),
    );
    providers.insert(
        "openai".to_string(),
        entry("OpenAI (GPT)", BILLING_OPENAI, &s.openai_api_key, None),
    );
    Ok(Json(json!({"providers": providers})))
}

/// `_provider_slug` in ai_cost_router.py.
fn provider_slug(ai_model: Option<&str>) -> String {
    let m = ai_model.unwrap_or("").trim().to_lowercase();
    if m == "openai" {
        return "gpt".to_string();
    }
    if m.is_empty() {
        "unknown".to_string()
    } else {
        m
    }
}

#[derive(Debug, Clone, sqlx::FromRow)]
struct CostGroupRow {
    ai_model: Option<String>,
    model_used: Option<String>,
    calls: Option<i64>,
    input_tokens: Option<i64>,
    output_tokens: Option<i64>,
    cost_usd: Option<f64>,
}

#[derive(Default, Clone, Copy)]
struct Accumulator {
    calls: i64,
    input_tokens: i64,
    output_tokens: i64,
    cost_usd: f64,
}

impl Accumulator {
    fn merge(&mut self, calls: i64, input_tokens: i64, output_tokens: i64, cost_usd: f64) {
        self.calls += calls;
        self.input_tokens += input_tokens;
        self.output_tokens += output_tokens;
        self.cost_usd += cost_usd;
    }

    fn model_json(&self, provider: &str, model_used: &str) -> Value {
        json!({
            "provider": provider,
            "model_used": model_used,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": py_round(self.cost_usd, 6),
        })
    }

    fn provider_json(&self, provider: &str) -> Value {
        json!({
            "provider": provider,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": py_round(self.cost_usd, 6),
        })
    }
}

/// GET /api/ai/cost-summary
async fn cost_summary(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let days = p.query_int("days", 7, None, None);
    p.finish()?;
    if !(1..=MAX_DAYS).contains(&days) {
        return Err(ApiError::bad_request(format!(
            "`days` must be between 1 and {MAX_DAYS}"
        )));
    }
    let since = utcnow() - chrono::Duration::days(days);
    let grouped: Vec<CostGroupRow> = sqlx::query_as(
        "SELECT ai_model, model_used, COUNT(*) AS calls, \
         SUM(COALESCE(input_tokens, 0)) AS input_tokens, \
         SUM(COALESCE(output_tokens, 0)) AS output_tokens, \
         SUM(COALESCE(cost_usd, 0.0)) AS cost_usd \
         FROM trading.ai_opinion_log WHERE user_id = $1 AND created_at >= $2 \
         GROUP BY ai_model, model_used",
    )
    .bind(user.user.id)
    .bind(since)
    .fetch_all(&state.db)
    .await?;

    let mut by_model: HashMap<(String, String), Accumulator> = HashMap::new();
    let mut by_provider: HashMap<String, Accumulator> = HashMap::new();
    for row in &grouped {
        let provider = provider_slug(row.ai_model.as_deref());
        let model_key = match row.model_used.as_deref() {
            None | Some("") => LEGACY_MODEL_LABEL.to_string(),
            Some(m) => m.to_string(),
        };
        let (calls, it, ot, cost) = (
            row.calls.unwrap_or(0),
            row.input_tokens.unwrap_or(0),
            row.output_tokens.unwrap_or(0),
            row.cost_usd.unwrap_or(0.0),
        );
        by_model
            .entry((provider.clone(), model_key))
            .or_default()
            .merge(calls, it, ot, cost);
        by_provider
            .entry(provider)
            .or_default()
            .merge(calls, it, ot, cost);
    }

    let mut model_keys: Vec<(String, String)> = by_model.keys().cloned().collect();
    model_keys.sort();
    let model_rows: Vec<Value> = model_keys
        .iter()
        .map(|(provider, model)| {
            by_model[&(provider.clone(), model.clone())].model_json(provider, model)
        })
        .collect();
    let mut provider_keys: Vec<String> = by_provider.keys().cloned().collect();
    provider_keys.sort();
    let provider_rows: Vec<Value> = provider_keys
        .iter()
        .map(|provider| by_provider[provider].provider_json(provider))
        .collect();

    // Totals sum the rounded provider rows, exactly like Python.
    let total_calls: i64 = by_provider.values().map(|a| a.calls).sum();
    let total_in: i64 = by_provider.values().map(|a| a.input_tokens).sum();
    let total_out: i64 = by_provider.values().map(|a| a.output_tokens).sum();
    let total_cost = py_round(
        by_provider.values().map(|a| py_round(a.cost_usd, 6)).sum(),
        6,
    );
    Ok(Json(json!({
        "days": days,
        "total_calls": total_calls,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "total_cost_usd": total_cost,
        "by_model": model_rows,
        "by_provider": provider_rows,
    })))
}

#[cfg(test)]
mod tests {
    use super::{api_key_preview, provider_slug};

    /// Parity ENCRYPTION_KEY (parity/conftest.py, test-only). This token was
    /// produced by backend/app/encryption.py `encrypt_value`; if the Rust
    /// Fernet stack stops interoping, this fails.
    const PARITY_KEY: &str = "emVuaXRoLXBhcml0eS1mZXJuZXQta2V5LTMyYnl0ZXM=";
    const PYTHON_MADE_TOKEN: &str = "gAAAAABqvKrthmBe1-15E_IEOfa224AEhhu0SlIoPO7_0IFIHEpeqMnva8sh7dMBgf0iOJSDyIN9YHGKK2bOmW7m8GIK7t7obR71GyGZFKOuehBjj95OTEk=";

    #[test]
    fn decrypts_python_produced_token() {
        let plain = crate::routes::mfa::decrypt_value(PYTHON_MADE_TOKEN, PARITY_KEY)
            .expect("python-produced token must decrypt in Rust");
        assert_eq!(plain, "parity-interop-probe-key-9271");
    }

    #[test]
    fn rust_encrypt_round_trips() {
        let token =
            super::encrypt_value("rust-interop-probe-key-4417", PARITY_KEY).expect("encrypt");
        assert!(token.starts_with("gAAAAA"));
        let plain = crate::routes::mfa::decrypt_value(&token, PARITY_KEY).expect("decrypt");
        assert_eq!(plain, "rust-interop-probe-key-4417");
    }

    #[test]
    fn preview_shapes() {
        assert_eq!(api_key_preview("", PARITY_KEY).expect("empty"), "...");
        assert_eq!(api_key_preview("abcd", PARITY_KEY).expect("short"), "...");
        assert_eq!(
            api_key_preview("GEMINI-PLAIN-LEGACY", PARITY_KEY).expect("plain"),
            "...GACY"
        );
        assert_eq!(
            api_key_preview(PYTHON_MADE_TOKEN, PARITY_KEY).expect("encrypted"),
            "...9271"
        );
    }

    #[test]
    fn slug_shapes() {
        assert_eq!(provider_slug(Some("openai")), "gpt");
        assert_eq!(provider_slug(Some(" OpenAI ")), "gpt");
        assert_eq!(provider_slug(Some("GPT")), "gpt");
        assert_eq!(provider_slug(None), "unknown");
        assert_eq!(provider_slug(Some("  ")), "unknown");
        assert_eq!(provider_slug(Some("Claude")), "claude");
    }
}
