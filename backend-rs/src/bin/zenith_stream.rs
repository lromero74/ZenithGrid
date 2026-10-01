//! zenith-stream: the Rust market-stream service (shadow stage, decision D).
//! Reads REDIS_URL from the backend's .env (ZENITH_ENV_FILE, default `.env`);
//! stream tuning comes from ZENITH_STREAM_* (see stream::service::StreamConfig).

#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

use zenith::config::Settings;
use zenith::stream::service::{StreamConfig, run};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();
    rustls::crypto::ring::default_provider()
        .install_default()
        .map_err(|_| anyhow::anyhow!("a TLS crypto provider was already installed"))?;
    let env_file = std::env::var("ZENITH_ENV_FILE").unwrap_or_else(|_| ".env".into());
    let settings = Settings::load(Some(&env_file))?;
    let cfg = StreamConfig::from_env(settings.redis_url, |k| std::env::var(k).ok())?;
    tracing::info!(
        "zenith-stream {} starting: namespace={} ws={} api={} shards={}",
        env!("CARGO_PKG_VERSION"),
        cfg.namespace.checkpoint,
        cfg.ws_url,
        cfg.api_url,
        cfg.shards
    );
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    run(cfg, async move {
        // systemd stops with SIGTERM; a terminal with Ctrl-C.
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {}
            _ = term.recv() => {}
        }
    })
    .await
}
