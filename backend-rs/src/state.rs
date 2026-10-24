use std::sync::Arc;

use chrono::NaiveDateTime;
use sqlx::PgPool;

use crate::config::Settings;
use crate::email::Mailer;
use crate::performance::ResourcePlan;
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
    /// Shared private-S3/local branding store used by public brand image routes.
    pub brand_assets: Arc<crate::brand::BrandAssets>,
    /// Resource plan computed once at startup (server_resources.py port).
    pub resource_plan: Arc<ResourcePlan>,
    /// Outbound transactional email (SES). Tests inject a fake.
    pub mailer: Arc<dyn Mailer>,
}
