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
