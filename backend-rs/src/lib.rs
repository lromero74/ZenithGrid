#![recursion_limit = "256"]
//! ZenithGrid v4 backend (Rust). Mirrors the Python FastAPI backend route for
//! route; see docs/RUST_MIGRATION_PLAN.md. Parity with Python is proven by the
//! differential suite in `parity/`.

pub mod access;
pub mod account_client;
pub mod auth;
pub mod blacklist;
pub mod bot_telemetry;
pub mod brand;
pub mod config;
pub mod cycle_runner;
pub mod db;
pub mod delegate;
pub mod dotenv;
pub mod email;
pub mod engine;
pub mod entry_gate;
pub mod error;
pub mod exchange;
pub mod friend_limiter;
pub mod jbody;
pub mod news_metrics;
pub mod order_validation;
pub mod params;
pub mod performance;
pub mod portfolio_cache;
pub mod precision;
mod precision_table;
pub mod pretrade_gate;
pub mod public_rate_limit;
pub mod pyfmt;
pub mod pytime;
pub mod ratelimit;
pub mod routes;
pub mod shadow_diff;
pub mod shadow_runner;
pub mod soft_block;
pub mod state;
pub mod stream;
pub mod trader_leader_lease;
pub mod trader_paper_execution;
pub mod trader_product_catalog;
pub mod trader_runtime;
pub mod trader_state_loaders;
pub mod version;

pub use state::AppState;

/// Build the full HTTP router (used by the binary and by tests).
pub fn app(state: AppState) -> axum::Router {
    routes::router()
        .with_state(state)
        .layer(axum::middleware::from_fn(public_rate_limit::layer))
}
