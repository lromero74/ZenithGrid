//! Port of app/routers/telegram_router.py: per-user Telegram notification
//! settings CRUD, the test-notification send, and the command webhook.
//!
//! Command texts are replies sent to Telegram (unobservable to HTTP
//! callers); the webhook itself always answers `{"status": "ok"}` for a
//! matched command and `{"status": "ignored"}` otherwise, like Python.
//! `/start` and `/stop` reuse the ported bots.rs lifecycle semantics
//! (seasonality gate, running-time accumulation); resting-order cancel needs
//! an exchange client (none here) and Python skips it without one too.

use std::sync::{Arc, LazyLock};
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use base64::Engine as _;
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};

pub const PREFERENCES_WRITE: &str = "preferences:write";
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pyfmt::py_str;
use crate::pytime::utcnow;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/telegram/settings",
            get(get_settings)
                .put(update_settings)
                .delete(remove_settings),
        )
        .route("/api/telegram/test", post(send_test_notification))
        .route("/api/telegram/webhook/{secret}", post(telegram_webhook))
}

#[derive(sqlx::FromRow)]
struct TelegramSettingsRow {
    id: i32,
    bot_token: String,
    chat_id: String,
    notify_order_filled: Option<bool>,
    notify_position_opened: Option<bool>,
    notify_position_closed: Option<bool>,
    notify_bot_started: Option<bool>,
    notify_bot_stopped: Option<bool>,
    commands_enabled: Option<bool>,
    webhook_secret: Option<String>,
}

/// `_secret_preview` in telegram_router.py: last 4 chars (`...XXXX`), `...`
/// when the secret is absent or too short to reveal safely. Never returns the
/// secret itself — GET/PUT settings must not leak the bot token or the
/// webhook secret.
fn secret_preview(secret: Option<&str>) -> String {
    let Some(secret) = secret.filter(|s| !s.is_empty()) else {
        return "...".to_string();
    };
    let chars: Vec<char> = secret.chars().collect();
    if chars.len() > 4 {
        format!("...{}", chars[chars.len() - 4..].iter().collect::<String>())
    } else {
        "...".to_string()
    }
}

/// `TelegramSettingsResponse` JSON (display only: presence flags + previews).
fn settings_json(row: &TelegramSettingsRow) -> Value {
    json!({
        "has_bot_token": !row.bot_token.is_empty(),
        "bot_token_preview": secret_preview(Some(&row.bot_token)),
        "has_webhook_secret": row.webhook_secret.as_deref().is_some_and(|s| !s.is_empty()),
        "webhook_secret_preview": secret_preview(row.webhook_secret.as_deref()),
        "chat_id": row.chat_id,
        "notify_order_filled": row.notify_order_filled.unwrap_or(true),
        "notify_position_opened": row.notify_position_opened.unwrap_or(true),
        "notify_position_closed": row.notify_position_closed.unwrap_or(true),
        "notify_bot_started": row.notify_bot_started.unwrap_or(true),
        "notify_bot_stopped": row.notify_bot_stopped.unwrap_or(true),
        "commands_enabled": row.commands_enabled.unwrap_or(false),
    })
}

const SETTINGS_COLUMNS: &str = "id, bot_token, chat_id, notify_order_filled, \
     notify_position_opened, notify_position_closed, notify_bot_started, notify_bot_stopped, \
     commands_enabled, webhook_secret";

async fn settings_for(
    state: &AppState,
    user_id: i32,
) -> Result<Option<TelegramSettingsRow>, ApiError> {
    let sql = format!("SELECT {SETTINGS_COLUMNS} FROM system.telegram_settings WHERE user_id = $1");
    Ok(sqlx::query_as(&sql)
        .bind(user_id)
        .fetch_optional(&state.db)
        .await?)
}

/// GET /api/telegram/settings -> get_settings (null when unconfigured).
async fn get_settings(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    Ok(Json(
        settings_for(&state, user.user.id)
            .await?
            .map(|row| settings_json(&row))
            .unwrap_or(Value::Null),
    ))
}

/// `secrets.token_urlsafe(32)`: 32 random bytes, urlsafe-base64, no padding.
fn new_webhook_secret() -> String {
    let mut bytes = [0u8; 32];
    rand::fill(&mut bytes);
    base64::prelude::BASE64_URL_SAFE_NO_PAD.encode(bytes)
}

/// PUT /api/telegram/settings -> update_settings (create or overwrite).
async fn update_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (bot_token, chat_id, filled, opened, closed, started, stopped, commands) = match &obj {
        None => (None, None, None, None, None, None, None, None),
        Some(o) => (
            jbody::req_str(&mut errors, o, o, "bot_token"),
            jbody::req_str(&mut errors, o, o, "chat_id"),
            jbody::opt_bool_default(&mut errors, o, "notify_order_filled", true),
            jbody::opt_bool_default(&mut errors, o, "notify_position_opened", true),
            jbody::opt_bool_default(&mut errors, o, "notify_position_closed", true),
            jbody::opt_bool_default(&mut errors, o, "notify_bot_started", true),
            jbody::opt_bool_default(&mut errors, o, "notify_bot_stopped", true),
            jbody::opt_bool_default(&mut errors, o, "commands_enabled", false),
        ),
    };
    errors.finish()?;
    let (bot_token, chat_id) = (bot_token.expect("validated"), chat_id.expect("validated"));
    let (filled, opened, closed, started, stopped, commands) = (
        filled.expect("validated"),
        opened.expect("validated"),
        closed.expect("validated"),
        started.expect("validated"),
        stopped.expect("validated"),
        commands.expect("validated"),
    );
    let me = user.user.id;
    if let Some(existing) = settings_for(&state, me).await? {
        // A fresh secret only when (re-)enabling without one yet; stable
        // across updates so a configured webhook URL keeps working.
        let secret = if commands && existing.webhook_secret.is_none() {
            Some(new_webhook_secret())
        } else {
            None
        };
        sqlx::query(
            "UPDATE system.telegram_settings SET bot_token = $1, chat_id = $2, \
             notify_order_filled = $3, notify_position_opened = $4, notify_position_closed = $5, \
             notify_bot_started = $6, notify_bot_stopped = $7, commands_enabled = $8, \
             webhook_secret = COALESCE($9, webhook_secret) WHERE id = $10",
        )
        .bind(&bot_token)
        .bind(&chat_id)
        .bind(filled)
        .bind(opened)
        .bind(closed)
        .bind(started)
        .bind(stopped)
        .bind(commands)
        .bind(secret)
        .bind(existing.id)
        .execute(&state.db)
        .await?;
        let row = settings_for(&state, me)
            .await?
            .ok_or_else(|| ApiError::internal("telegram settings vanished"))?;
        return Ok(Json(settings_json(&row)));
    }
    let secret: Option<String> = commands.then(new_webhook_secret);
    let row: TelegramSettingsRow = sqlx::query_as(&format!(
        "INSERT INTO system.telegram_settings (user_id, bot_token, chat_id, notify_order_filled, \
         notify_position_opened, notify_position_closed, notify_bot_started, notify_bot_stopped, \
         commands_enabled, webhook_secret) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) \
         RETURNING {SETTINGS_COLUMNS}"
    ))
    .bind(me)
    .bind(&bot_token)
    .bind(&chat_id)
    .bind(filled)
    .bind(opened)
    .bind(closed)
    .bind(started)
    .bind(stopped)
    .bind(commands)
    .bind(secret)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(settings_json(&row)))
}

/// DELETE /api/telegram/settings -> remove_settings.
async fn remove_settings(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let deleted = sqlx::query("DELETE FROM system.telegram_settings WHERE user_id = $1")
        .bind(user.user.id)
        .execute(&state.db)
        .await?
        .rows_affected();
    if deleted == 0 {
        return Err(ApiError::not_found("Telegram settings not found"));
    }
    Ok(Json(json!({ "status": "deleted" })))
}

// ---------------------------------------------------------------------------
// Test notification (outbound Telegram Bot API call, 10s timeout like Python)
// ---------------------------------------------------------------------------

static TG_CLIENT: LazyLock<reqwest::Client> = LazyLock::new(|| {
    let mut roots = rustls::RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let tls = rustls::ClientConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_safe_default_protocol_versions()
    .expect("tls provider")
    .with_root_certificates(roots)
    .with_no_client_auth();
    reqwest::Client::builder()
        .use_preconfigured_tls(tls)
        .timeout(Duration::from_secs(10))
        .build()
        .expect("telegram http client")
});

const TEST_TEXT: &str = "✅ <b>ZenithGrid Telegram Integration</b>\nTest notification successful! \
     You will receive trade and bot notifications here.";

/// `send_telegram_message`: True only on Telegram API 200, False on any
/// failure (mirrors Python's True/False contract, including timeouts).
async fn send_telegram_message(bot_token: &str, chat_id: &str, text: &str) -> bool {
    let url = format!("https://api.telegram.org/bot{bot_token}/sendMessage");
    let resp = TG_CLIENT
        .post(url)
        .json(&json!({ "chat_id": chat_id, "text": text, "parse_mode": "HTML" }))
        .send()
        .await;
    match resp {
        Err(e) => {
            tracing::warn!("Telegram message send failed: {e}");
            false
        }
        Ok(r) => {
            if r.status() != reqwest::StatusCode::OK {
                return false;
            }
            true
        }
    }
}

/// POST /api/telegram/test -> send_test_notification.
async fn send_test_notification(
    State(_state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (bot_token, chat_id) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_str(&mut errors, o, o, "bot_token"),
            jbody::req_str(&mut errors, o, o, "chat_id"),
        ),
    };
    errors.finish()?;
    let (bot_token, chat_id) = (bot_token.expect("validated"), chat_id.expect("validated"));
    if !send_telegram_message(&bot_token, &chat_id, TEST_TEXT).await {
        return Err(ApiError::bad_request(
            "Failed to send test message. Check your bot token and chat ID.",
        ));
    }
    Ok(Json(json!({ "status": "ok" })))
}

// ---------------------------------------------------------------------------
// Webhook command dispatch (no auth: the secret path segment is the credential)
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct WebhookBotRow {
    id: i32,
    name: Option<String>,
    strategy_type: Option<String>,
    is_active: Option<bool>,
    product_id: Option<String>,
    product_ids: Option<Value>,
    last_started_at: Option<NaiveDateTime>,
    total_running_seconds: Option<f64>,
}

#[derive(sqlx::FromRow)]
struct WebhookPositionRow {
    product_id: Option<String>,
    total_quote_spent: Option<f64>,
    profit_quote: Option<f64>,
    profit_percentage: Option<f64>,
}

/// `Bot.get_trading_pairs`: junction pairs win when the configured quotes
/// collapse to one currency, else the junction list; without junction rows
/// the configured `product_ids` (or legacy `product_id`). Truthy non-string
/// items crash Python (`in`/`join` on an int) — mirrored as a 500 here.
fn trading_pairs(
    product_ids: &Option<Value>,
    product_id: &Option<String>,
    junction: &[String],
) -> ApiResult<Vec<String>> {
    let mut configured: Vec<String> = Vec::new();
    if let Some(Value::Array(items)) = product_ids {
        for item in items {
            match item {
                Value::String(s) if !s.is_empty() => configured.push(s.clone()),
                Value::Null => {}
                Value::Bool(false) => {}
                Value::Number(n) if n.as_f64() == Some(0.0) => {}
                Value::Array(a) if a.is_empty() => {}
                Value::Object(o) if o.is_empty() => {}
                Value::String(_) => {}
                _ => return Err(ApiError::internal("non-string product id")),
            }
        }
    }
    if configured.is_empty()
        && let Some(pid) = product_id
    {
        configured.push(pid.clone());
    }
    if junction.is_empty() {
        return Ok(configured);
    }
    let quotes: std::collections::HashSet<String> = configured
        .iter()
        .filter_map(|pid| pid.rsplit_once('-').map(|(_, q)| q.to_uppercase()))
        .collect();
    if quotes.len() == 1 {
        let quote = quotes.into_iter().next().expect("one quote");
        let matching: Vec<String> = junction
            .iter()
            .filter(|j| {
                j.rsplit_once('-')
                    .is_some_and(|(_, q)| q.to_uppercase() == quote)
            })
            .cloned()
            .collect();
        if matching.is_empty() {
            return Ok(configured);
        }
        return Ok(matching);
    }
    Ok(junction.to_vec())
}

fn status_line(name: &str, active: bool, pairs: &[String]) -> String {
    let emoji = if active { "▶️" } else { "⏹️" };
    format!("{emoji} {name} [{}]", pairs.join(", "))
}

/// `/status`: summary of all the user's bots (at most 3 pairs each).
async fn cmd_status(state: &AppState, user_id: i32) -> ApiResult<Option<String>> {
    let bots: Vec<WebhookBotRow> = sqlx::query_as(
        "SELECT id, name, strategy_type, is_active, product_id, product_ids, \
         last_started_at, total_running_seconds FROM trading.bots WHERE user_id = $1",
    )
    .bind(user_id)
    .fetch_all(&state.db)
    .await?;
    if bots.is_empty() {
        return Ok(Some("No bots configured.".to_string()));
    }
    let ids: Vec<i32> = bots.iter().map(|b| b.id).collect();
    let junction: Vec<(i32, String)> = sqlx::query_as(
        "SELECT bot_id, product_id FROM trading.bot_products WHERE bot_id = ANY($1) ORDER BY id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut active = 0;
    let mut lines = vec![format!("🤖 <b>Bots: {}</b>", bots.len())];
    let mut enriched: Vec<String> = Vec::with_capacity(bots.len());
    for bot in &bots {
        if bot.is_active.unwrap_or(false) {
            active += 1;
        }
        let junction_pairs: Vec<String> = junction
            .iter()
            .filter(|(bid, _)| *bid == bot.id)
            .map(|(_, pid)| pid.clone())
            .collect();
        let pairs = trading_pairs(&bot.product_ids, &bot.product_id, &junction_pairs)?;
        enriched.push(status_line(
            &bot.name.clone().unwrap_or_default(),
            bot.is_active.unwrap_or(false),
            &pairs[..pairs.len().min(3)],
        ));
    }
    lines[0] = format!("🤖 <b>Bots: {}</b> ({active} active)", bots.len());
    lines.extend(enriched);
    Ok(Some(lines.join("\n")))
}

/// Real-money scope: the user's positions excluding paper-trading accounts.
/// Legacy rows with no account link count as real, like Python.
async fn paper_account_ids(state: &AppState, user_id: i32) -> Result<Vec<i32>, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT id FROM trading.accounts WHERE user_id = $1 AND is_paper_trading IS TRUE",
    )
    .bind(user_id)
    .fetch_all(&state.db)
    .await?)
}

/// `/positions`: open real-money positions.
async fn cmd_positions(state: &AppState, user_id: i32) -> ApiResult<Option<String>> {
    let paper = paper_account_ids(state, user_id).await?;
    let rows: Vec<WebhookPositionRow> = sqlx::query_as(
        "SELECT product_id, total_quote_spent, profit_quote, profit_percentage \
         FROM trading.positions WHERE user_id = $1 AND status = 'open' \
         AND (account_id IS NULL OR account_id != ALL($2))",
    )
    .bind(user_id)
    .bind(&paper)
    .fetch_all(&state.db)
    .await?;
    if rows.is_empty() {
        return Ok(Some("No open positions.".to_string()));
    }
    let mut lines = vec![format!("📂 <b>Open Positions: {}</b>", rows.len())];
    for pos in rows.iter().take(10) {
        // None here crashes Python (unsupported format) — same 500 shape.
        let Some(spent) = pos.total_quote_spent else {
            return Err(ApiError::internal("position missing total_quote_spent"));
        };
        let profit = match pos.profit_percentage {
            Some(pct) => format!(" ({pct:.2}%)"),
            None => String::new(),
        };
        lines.push(format!(
            "  {} — {spent:.4}{profit}",
            pos.product_id.clone().unwrap_or_else(|| "None".to_string())
        ));
    }
    if rows.len() > 10 {
        lines.push(format!("  ... and {} more", rows.len() - 10));
    }
    Ok(Some(lines.join("\n")))
}

/// `/pnl`: today's closed P&L, real-money accounts only (id-ordered sums).
async fn cmd_pnl(state: &AppState, user_id: i32) -> ApiResult<Option<String>> {
    let paper = paper_account_ids(state, user_id).await?;
    let today_start = utcnow().date().and_hms_opt(0, 0, 0).expect("midnight");
    let rows: Vec<WebhookPositionRow> = sqlx::query_as(
        "SELECT product_id, total_quote_spent, profit_quote, profit_percentage \
         FROM trading.positions WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2 \
         AND (account_id IS NULL OR account_id != ALL($3)) ORDER BY id",
    )
    .bind(user_id)
    .bind(today_start)
    .bind(&paper)
    .fetch_all(&state.db)
    .await?;
    // Python sums with `+` from int 0 in result order (no ORDER BY in the
    // query, but the parity seed inserts in id order); the ORDER BY id above
    // matches that plan order. No neg-zero normalization: f"{x:.4f}" prints
    // "-0.0000" for -0.0 in both languages.
    let mut total = 0.0;
    let mut wins = 0;
    for pos in &rows {
        total += pos.profit_quote.unwrap_or(0.0);
        if pos.profit_quote.unwrap_or(0.0) > 0.0 {
            wins += 1;
        }
    }
    Ok(Some(format!(
        "💰 <b>Today's P&L</b>\nClosed: {} ({wins}W / {}L)\nProfit: {total:.4}",
        rows.len(),
        rows.len() - wins
    )))
}

const HELP_TEXT: &str = "ZenithGrid Bot Commands:\n/status — Summary of all bots\n/positions — Open positions\n/pnl — Today's P&L\n/start <bot_name> — Start a bot\n/stop <bot_name> — Stop a bot\n/help — Show this help";

/// Seasonality gate for telegram `/start`, mirroring the ported
/// `POST /api/bots/{id}/start`: an enabled setting blocks non-grid bots.
/// (Python consults the live season detector past this point, which has no
/// offline equivalent; the enabled corner reports the generic block reason.)
async fn seasonality_blocked(state: &AppState, bot: &WebhookBotRow) -> Result<bool, ApiError> {
    let setting: Option<(Option<String>,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = 'seasonality_enabled'")
            .fetch_optional(&state.db)
            .await?;
    let enabled = setting.is_some_and(|(v,)| v.as_deref() == Some("true"));
    Ok(enabled && bot.strategy_type.as_deref() != Some("grid_trading"))
}

/// `/start` / `/stop` over the user's own bots (name match is exact).
async fn cmd_start_stop(
    state: &AppState,
    user_id: i32,
    start: bool,
    arg: &str,
) -> ApiResult<Option<String>> {
    let verb = if start { "/start" } else { "/stop" };
    if arg.is_empty() {
        return Ok(Some(format!("Usage: {verb} <bot_name>")));
    }
    let bots: Vec<WebhookBotRow> = sqlx::query_as(
        "SELECT id, name, strategy_type, is_active, product_id, product_ids, \
         last_started_at, total_running_seconds FROM trading.bots WHERE user_id = $1 AND name = $2",
    )
    .bind(user_id)
    .bind(arg)
    .fetch_all(&state.db)
    .await?;
    let Some(bot) = bots.into_iter().next() else {
        return Ok(Some(format!("❌ Bot '{arg}' not found.")));
    };
    let name = bot.name.clone().unwrap_or_default();
    let now = utcnow();
    if start {
        if bot.is_active.unwrap_or(false) {
            return Ok(Some(format!("⏭️ '{name}' is already running.")));
        }
        if seasonality_blocked(state, &bot).await? {
            return Ok(Some(format!(
                "❌ Cannot start '{name}': Blocked by seasonality. \
                 Disable seasonality tracking to override."
            )));
        }
        sqlx::query(
            "UPDATE trading.bots SET is_active = TRUE, last_started_at = $1, updated_at = $1, \
             seasonality_paused = FALSE WHERE id = $2",
        )
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
        return Ok(Some(format!("▶️ Started '{name}'")));
    }
    if !bot.is_active.unwrap_or(false) {
        return Ok(Some(format!("⏭️ '{name}' is already stopped.")));
    }
    // deactivate_bot: accumulate running time, clear the start marker.
    // Resting-order cancel needs an exchange client (none here); with no
    // client Python skips it too.
    let mut total = bot.total_running_seconds.unwrap_or(0.0);
    if let Some(started) = bot.last_started_at {
        total += (now - started).num_milliseconds() as f64 / 1000.0;
    }
    sqlx::query(
        "UPDATE trading.bots SET is_active = FALSE, total_running_seconds = $1, \
         last_started_at = NULL, updated_at = $2, seasonality_paused = FALSE WHERE id = $3",
    )
    .bind(total)
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    Ok(Some(format!("⏹️ Stopped '{name}'")))
}

/// POST /api/telegram/webhook/{secret} -> telegram_webhook.
async fn telegram_webhook(
    State(state): State<AppState>,
    Path(secret): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (update_id, message) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_int(&mut errors, o, o, "update_id", None, None),
            jbody::opt_dict(&mut errors, o, "message"),
        ),
    };
    errors.finish()?;
    let (update_id, message) = (update_id.expect("validated"), message.expect("validated"));
    let _ = update_id;
    let Some(message) = message else {
        return Ok(Json(json!({ "status": "ignored" })));
    };
    // message.get("text", ""): missing -> ""; present-but-null/non-string
    // crashes Python (None.startswith) — same 500 shape here.
    let text = match message.get("text") {
        None => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err(ApiError::internal("non-string message text")),
    };
    if !text.starts_with('/') {
        return Ok(Json(json!({ "status": "ignored" })));
    }
    // message.get("chat", {}).get("id", ""): a non-dict chat crashes Python.
    let chat_id = match message.get("chat") {
        None => String::new(),
        Some(Value::Object(chat)) => match chat.get("id") {
            None => String::new(),
            Some(id) => py_str(id),
        },
        Some(_) => return Err(ApiError::internal("non-dict message chat")),
    };
    let settings: Option<TelegramSettingsRow> = sqlx::query_as(&format!(
        "SELECT {SETTINGS_COLUMNS} FROM system.telegram_settings \
         WHERE chat_id = $1 AND webhook_secret = $2 AND commands_enabled IS TRUE"
    ))
    .bind(&chat_id)
    .bind(&secret)
    .fetch_optional(&state.db)
    .await?;
    let Some(settings) = settings else {
        return Ok(Json(json!({ "status": "ignored" })));
    };
    // handle_telegram_command re-resolves the user by (bot_token, chat_id).
    let linked: Option<(i32,)> = sqlx::query_as(
        "SELECT user_id FROM system.telegram_settings WHERE bot_token = $1 AND chat_id = $2",
    )
    .bind(&settings.bot_token)
    .bind(&settings.chat_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((user_id,)) = linked else {
        return Ok(Json(json!({ "status": "ignored" })));
    };
    let trimmed = text.trim();
    let mut parts = trimmed.splitn(2, |c: char| c.is_whitespace());
    let command = parts.next().unwrap_or("").to_lowercase();
    let arg = parts.next().unwrap_or("").trim();
    let response: Option<String> = match command.as_str() {
        "/status" => cmd_status(&state, user_id).await?,
        "/positions" => cmd_positions(&state, user_id).await?,
        "/pnl" => cmd_pnl(&state, user_id).await?,
        "/start" => cmd_start_stop(&state, user_id, true, arg).await?,
        "/stop" => cmd_start_stop(&state, user_id, false, arg).await?,
        "/help" => Some(HELP_TEXT.to_string()),
        _ => None,
    };
    if let Some(text) = response
        && !text.is_empty()
    {
        send_telegram_message(&settings.bot_token, &settings.chat_id, &text).await;
    }
    Ok(Json(json!({ "status": "ok" })))
}

#[cfg(test)]
mod tests {
    use super::secret_preview;

    /// `_secret_preview` in telegram_router.py: identical for None, empty,
    /// short, and long secrets. The plaintext itself never comes back.
    #[test]
    fn secret_preview_shapes() {
        assert_eq!(secret_preview(None), "...");
        assert_eq!(secret_preview(Some("")), "...");
        assert_eq!(secret_preview(Some("t")), "...");
        assert_eq!(secret_preview(Some("abcd")), "...");
        assert_eq!(secret_preview(Some("abcde")), "...bcde");
        assert_eq!(secret_preview(Some("parity-secret-user")), "...user");
    }
}
