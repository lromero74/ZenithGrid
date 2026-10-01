use std::sync::Arc;

use chrono::NaiveDateTime;
use sqlx::PgPool;

use crate::config::Settings;
use crate::version::GitVersion;

#[derive(Clone)]
pub struct AppState {
    pub settings: Arc<Settings>,
    pub db: PgPool,
    pub version: Arc<GitVersion>,
    /// Captured once at process start (system_router._STARTUP_TIME).
    pub started_at: NaiveDateTime,
    /// brand_service.get_brand() result, loaded once.
    pub brand: Arc<serde_json::Value>,
}
