//! Port of the Valkey-backed stream-health reads in
//! `app/routers/system_router.py` (`/api/market-stream/health`, `/warmup`) and
//! `GET /api/product-precision/{product_id}` in `market_data_router.py`.
//!
//! Deliberately NOT ported (stay Python, PYTHON_ONLY in the ledger):
//! - `/api/system/{shutdown-status,prepare-shutdown,cancel-shutdown}`,
//!   `/api/system/pair-monitor/{status,sync}`, `/api/monitor/{start,stop}`:
//!   all call into in-process singletons of the web process (shutdown
//!   manager, trading-pair monitor, price monitor), not DB/Redis state.
//! - `GET /api/coin-icons/{symbol}`: proxies CoinCap over the network and
//!   writes a disk cache; parity blocks outbound network by design.

use axum::extract::{Path, State};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::Superuser;
use crate::bot_telemetry::redis_get;
use crate::error::{ApiError, ApiResult};

const HEALTH_KEY: &str = "zenith:market-stream:health";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/market-stream/health", get(get_market_stream_health))
        .route("/api/market-stream/warmup", get(get_market_stream_warmup))
        .route(
            "/api/product-precision/{product_id}",
            get(get_product_precision),
        )
}

/// `_published_stream_health`: any Redis failure, missing key, invalid JSON
/// or non-object payload is a 503 (Python catches every exception).
async fn published_stream_health(state: &AppState) -> ApiResult<Map<String, Value>> {
    let unavailable = || ApiError::service_unavailable("Market stream health is unavailable");
    let raw = redis_get(&state.settings.redis_url, HEALTH_KEY)
        .await
        .ok_or_else(unavailable)?;
    match serde_json::from_str::<Value>(&raw) {
        Ok(Value::Object(map)) => Ok(map),
        _ => Err(unavailable()),
    }
}

async fn get_market_stream_health(
    _user: Superuser,
    State(state): State<AppState>,
) -> ApiResult<Json<Value>> {
    Ok(Json(Value::Object(published_stream_health(&state).await?)))
}

async fn get_market_stream_warmup(
    _user: Superuser,
    State(state): State<AppState>,
) -> ApiResult<Json<Value>> {
    let health = published_stream_health(&state).await?;
    match health.get("warmup") {
        Some(w @ Value::Object(_)) => Ok(Json(w.clone())),
        _ => Err(ApiError::service_unavailable(
            "Quote warmup progress is unavailable",
        )),
    }
}

/// `app.product_precision.get_precision_data`: runtime cache file first, then
/// the tracked seed, else empty. Read per request (Python caches per process;
/// re-reading only picks up the trader's later writes sooner).
fn precision_data() -> Result<Map<String, Value>, String> {
    let dir = crate::routes::news::backend_dir().join("app");
    for name in ["product_precision.json", "product_precision.seed.json"] {
        let path = dir.join(name);
        if path.exists() {
            let text = std::fs::read_to_string(&path).map_err(|e| e.to_string())?;
            return match serde_json::from_str::<Value>(&text) {
                Ok(Value::Object(m)) => Ok(m),
                Ok(_) => Err("precision data is not an object".into()),
                Err(e) => Err(e.to_string()),
            };
        }
    }
    Ok(Map::new())
}

async fn get_product_precision(Path(product_id): Path<String>) -> ApiResult<Json<Value>> {
    let data = precision_data().map_err(ApiError::internal)?;
    let Some(entry) = data.get(&product_id) else {
        // Python: quote = split("-")[1] if "-" in id else "BTC"
        let quote = product_id.split('-').nth(1).unwrap_or("BTC");
        return Ok(Json(if quote == "USD" {
            json!({"product_id": product_id, "quote_increment": "0.01",
                   "quote_decimals": 2, "base_increment": "0.00000001"})
        } else {
            json!({"product_id": product_id, "quote_increment": "0.00000001",
                   "quote_decimals": 8, "base_increment": "0.00000001"})
        }));
    };
    let Some(obj) = entry.as_object() else {
        return Err(ApiError::internal("precision entry is not an object"));
    };
    let get = |k: &str, d: Value| obj.get(k).cloned().unwrap_or(d);
    Ok(Json(json!({
        "product_id": product_id,
        "quote_increment": get("quote_increment", json!("0.00000001")),
        "quote_decimals": get("quote_decimals", json!(8)),
        "base_increment": get("base_increment", json!("0.00000001")),
    })))
}
