//! Port of app/routers/system_router.py.

use axum::extract::State;
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Value, json};

use crate::AppState;
use crate::pytime::isoformat;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/health", get(health_check))
        .route("/api/health/version", get(health_check))
        .route("/api/", get(root))
        .route("/api/brand", get(brand))
}

/// GET /api/health, /api/health/version
async fn health_check(State(state): State<AppState>) -> Json<Value> {
    Json(json!({
        "status": "ok",
        "version": state.version.get(),
        "process_role": state.settings.process_role,
        "single_user_mode": state.settings.single_user_mode,
        "started_at": isoformat(&state.started_at),
    }))
}

/// GET /api/
async fn root(State(state): State<AppState>) -> Json<Value> {
    let current = state.version.get();
    let latest = state.version.latest_release_tag();
    let short_name = state
        .brand
        .get("shortName")
        .and_then(Value::as_str)
        .unwrap_or_default();
    Json(json!({
        "message": format!("{short_name} Trading API"),
        "status": "running",
        "version": current,
        "latest_version": latest,
        "update_available": state.version.is_update_available(&current, &latest),
        "startup_time": isoformat(&state.started_at),
    }))
}

/// GET /api/brand (public: needed before login)
async fn brand(State(state): State<AppState>) -> Json<Value> {
    Json((*state.brand).clone())
}
