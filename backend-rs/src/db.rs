//! PostgreSQL connection setup mirroring app/database.py `_pg_server_settings`.

use std::str::FromStr;

use sqlx::postgres::PgConnectOptions;

/// Same search_path as the Python engine, so unqualified names resolve alike.
pub const SEARCH_PATH: &str = "auth,trading,reporting,social,content,system,public";

/// Fixed sqlx pool size (single pool; Python splits write/read from the
/// resource plan). Shared by main.rs and the capacity endpoint so the
/// reported capacity cannot drift from the real cap.
pub const DB_POOL_MAX_CONNECTIONS: u32 = 10;

pub fn connect_options(database_url: &str) -> anyhow::Result<PgConnectOptions> {
    let role = std::env::var("PROCESS_ROLE")
        .unwrap_or_else(|_| "combined".into())
        .to_lowercase();
    Ok(PgConnectOptions::from_str(database_url)?
        .options([
            ("search_path", SEARCH_PATH),
            ("idle_in_transaction_session_timeout", "900000"),
        ])
        .application_name(&format!("zenithgrid-rs-{role}")))
}
