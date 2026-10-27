//! Dev/test-only runtime shell. No decision scheduler or order transport is wired here.

use std::future::IntoFuture;
use std::net::SocketAddr;
use std::sync::Arc;

use sqlx::postgres::PgPoolOptions;
use zenith::config::{Settings, parse_bool};
use zenith::trader_leader_lease::{RedisLeaseStore, SystemClock, TraderLease};
use zenith::trader_runtime::trader_health_router;

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();

    let env_file = std::env::var("ZENITH_ENV_FILE").unwrap_or_else(|_| ".env".into());
    let settings = Settings::load(Some(&env_file))?;
    if !settings.process_role.eq_ignore_ascii_case("trader") {
        anyhow::bail!("zenith-trader requires PROCESS_ROLE=trader");
    }

    let handover_enabled = match std::env::var("ZENITH_TRADER_HANDOVER") {
        Ok(value) => parse_bool(&value)
            .ok_or_else(|| anyhow::anyhow!("ZENITH_TRADER_HANDOVER must be a boolean"))?,
        Err(std::env::VarError::NotPresent) => false,
        Err(error) => return Err(error.into()),
    };
    let configured_key = std::env::var("ZENITH_TRADER_LEASE_KEY").ok();
    let lease_config = zenith::trader_runtime::validated_trader_lease_config(
        &settings.environment,
        &settings.redis_url,
        configured_key.as_deref(),
        handover_enabled,
    )
    .map_err(anyhow::Error::msg)?;

    // The environment/key guard above runs before either connection is opened.
    let db = PgPoolOptions::new()
        .max_connections(zenith::db::DB_POOL_MAX_CONNECTIONS)
        .connect(&settings.database_url)
        .await?;
    let store = Arc::new(
        RedisLeaseStore::connect(&settings.redis_url)
            .await
            .map_err(anyhow::Error::msg)?,
    );
    let lease = TraderLease::acquire(store, Arc::new(SystemClock), lease_config).await?;
    lease.assert_held()?;

    // Do not advertise readiness until the DB pool is connected and this process holds its
    // configured token-checked lease. The dev/test default cannot address the production key.
    let host = std::env::var("ZENITH_TRADER_HOST").unwrap_or_else(|_| "127.0.0.1".into());
    let port = std::env::var("ZENITH_TRADER_PORT")
        .ok()
        .and_then(|value| value.parse::<u16>().ok())
        .unwrap_or(8201);
    let address: SocketAddr = format!("{host}:{port}").parse()?;
    let listener = match tokio::net::TcpListener::bind(address).await {
        Ok(listener) => listener,
        Err(error) => {
            let _ = lease.release().await;
            return Err(error.into());
        }
    };

    let (shutdown_tx, shutdown_rx) = tokio::sync::oneshot::channel();
    let server = axum::serve(listener, trader_health_router("trader"))
        .with_graceful_shutdown(async move {
            let _ = shutdown_rx.await;
        })
        .into_future();
    tokio::pin!(server);
    let mut shutdown_tx = Some(shutdown_tx);
    tracing::info!("zenith-trader dev/test skeleton ready on {address}; orders disabled");

    let shutdown_result = tokio::select! {
        result = &mut server => result.map_err(anyhow::Error::from),
        signal = tokio::signal::ctrl_c() => {
            if let Some(shutdown_tx) = shutdown_tx.take() {
                let _ = shutdown_tx.send(());
            }
            let server_result = server.await.map_err(anyhow::Error::from);
            match signal {
                Ok(()) => server_result,
                Err(error) => Err(error.into()),
            }
        }
        loss = lease.wait_lost() => {
            tracing::error!("trading lease lost; stopping health endpoint fail-closed: {loss}");
            if let Some(shutdown_tx) = shutdown_tx.take() {
                let _ = shutdown_tx.send(());
            }
            let _ = server.await;
            Err(anyhow::anyhow!("trading lease lost: {loss}"))
        }
    };

    db.close().await;
    let released = lease.release().await?;
    if !released && shutdown_result.is_ok() {
        anyhow::bail!("trading lease token changed during shutdown");
    }
    shutdown_result
}
